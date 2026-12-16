"""Real PostgreSQL + M1 + M4 + Node/ELK + PortableStore E2E persistence proofs."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.platform.analysis.architecture.dto import ArchitectureVersionResponse
from backend.platform.delivery.contracts import (
    AcceptedOutput,
    ArtifactReference,
    CandidateSeal,
    DeliveryFailure,
    DeliveryPolicy,
    DiagramTemplate,
    HandlerProfile,
    OutputDigests,
    PreparedOutput,
    ProducerProfile,
    RetryClass,
    WorkExecutionContext,
    WorkIdentity,
    WorkKind,
    WorkSlot,
    fingerprint,
)
from backend.platform.delivery.persistence import (
    DELIVERY_TABLES,
    DeliveryAttemptModel,
    DeliveryWorkModel,
)
from backend.platform.delivery.publication import ReadyValidation
from backend.platform.delivery.registry import HandlerRegistration, WorkHandlerRegistry
from backend.platform.delivery.service import (
    DeliveryCoordinator,
    DeliveryExecutionFailure,
    FleetManifest,
)
from backend.platform.delivery.source import PublishedVersionReader
from backend.platform.diagrams.artifacts import (
    LocalGeneratedArtifactStore,
    PortableCandidateWriter,
)
from backend.platform.diagrams.builders import build_from_source
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.contracts import CanonicalDiagramScope
from backend.platform.diagrams.cursors import CursorSigner
from backend.platform.diagrams.dependencies import _portable_runtime_lock
from backend.platform.diagrams.export import prepare_layout
from backend.platform.diagrams.fonts import DiagramFonts
from backend.platform.diagrams.layout import create_layout_profile
from backend.platform.diagrams.local_layout import LocalLayoutEngine
from backend.platform.diagrams.persistence import DiagramGenerationModel
from backend.platform.diagrams.query import SourceBudget
from backend.platform.diagrams.repository import (
    DatabaseReadAuthority,
    DiagramPublicationPort,
    DiagramQueryRepository,
    DiagramRepository,
)
from backend.platform.diagrams.service import (
    DiagramReader,
    DiagramService,
    DiagramWorkHandler,
)
from tests.p5.delivery.test_rollout import (
    PublicSourceFixture,
    RecordingPublisher,
    budgets,
)
from tests.p5.diagrams.test_builders import monorepo
from tests.p5.diagrams.test_database import diagram_db  # noqa: F401


class _DatasetSourceAdapter:
    def __init__(self, dataset) -> None:
        self._dataset = dataset

    def header(self, _scope, _budget):
        return self._dataset.completeness

    def scan(self, collection: str, _scope, _budget):
        return iter(getattr(self._dataset, collection))


class _NoopHandler:
    def execute(self, context: WorkExecutionContext) -> PreparedOutput:
        return PreparedOutput(
            attempt=context.attempt,
            candidate=CandidateSeal(
                generation_id=uuid4(),
                artifact_id=uuid4(),
                size_bytes=1,
                digests=OutputDigests(content="0" * 64),
                sealed=True,
            ),
        )


class _NoopPublicationPort:
    def __init__(self, _session) -> None:
        self.reference = None

    def publish_prepared(self, prepared, _context):
        work = prepared.attempt.work
        seal = prepared.candidate
        self.reference = ArtifactReference(
            scope=work.scope,
            binding=work.binding,
            input_fingerprint=work.input_fingerprint,
            resource_id=uuid4(),
            candidate_id=prepared.attempt.candidate_id,
            generation_id=seal.generation_id,
            artifact_id=seal.artifact_id,
            size_bytes=seal.size_bytes,
            digests=seal.digests,
            sealed=True,
        )
        return AcceptedOutput(reference=self.reference)

    def validate_ready(self, reference, _context):
        return ReadyValidation(reference=reference)


class _FailOnceDataFlowHandler:
    def __init__(self, inner: DiagramWorkHandler) -> None:
        self.inner = inner
        self.calls = 0

    def execute(self, context: WorkExecutionContext) -> PreparedOutput:
        self.calls += 1
        if self.calls == 1:
            raise DeliveryExecutionFailure(
                DeliveryFailure(
                    code="diagram_store_unavailable",
                    retry_class=RetryClass.TRANSIENT,
                    source_capability="diagrams",
                )
            )
        return self.inner.execute(context)


def _build_e2e_harness(
    engine,
    store_root: Path,
    *,
    fail_data_flow_once: bool = False,
):
    with engine.begin() as connection:
        for table in DELIVERY_TABLES:
            table.create(connection, checkfirst=True)

    limits = DiagramLimits()
    lock = _portable_runtime_lock()
    fonts = DiagramFonts()
    try:
        font_digest = fonts.manifest_digest()
    finally:
        fonts.close()

    writer = PortableCandidateWriter(store_root)
    diagram_repo = DiagramRepository(engine)
    dataset = monorepo()

    adapter = _DatasetSourceAdapter(dataset)

    @contextmanager
    def diagram_source(_budget):
        yield adapter

    def _diagram_profile(template: DiagramTemplate) -> HandlerProfile:
        return HandlerProfile(
            slot=WorkSlot(kind=WorkKind.DIAGRAM, template=template),
            profile=ProducerProfile(
                producer_id="stacksense.diagrams",
                producer_version="1.0.0",
                generator_version="1.0.0",
                output_schema_version="1.0.0",
                configuration_fingerprint=fingerprint(
                    "e2e.diagrams", {"template": template.value}
                ),
            ),
        )

    registrations: list[HandlerRegistration] = []
    for template in DiagramTemplate:
        binding = _diagram_profile(template)
        layout_name = {
            DiagramTemplate.OVERVIEW: "system_overview_v2",
            DiagramTemplate.COMPONENT: "component_architecture_v2",
            DiagramTemplate.DEPENDENCY: "dependency_map_v2",
            DiagramTemplate.DATA_FLOW: "data_flow_v2",
        }[template]
        handler: object = DiagramWorkHandler(
            binding=binding,
            repository=diagram_repo,
            source=diagram_source,
            layout=LocalLayoutEngine(limits),
            profile=create_layout_profile(layout_name, lock, font_digest),
            limits=limits,
            writer=writer,
        )
        if fail_data_flow_once and template == DiagramTemplate.DATA_FLOW:
            handler = _FailOnceDataFlowHandler(handler)  # type: ignore[arg-type]
        registrations.append(
            HandlerRegistration(
                binding=binding,
                handler=handler,  # type: ignore[arg-type]
                publication_factory=DiagramPublicationPort,
            )
        )

    # Search & report stubs so DeliveryPolicy's 6 slots are complete.
    search_binding = HandlerProfile(
        slot=WorkSlot(kind=WorkKind.SEARCH),
        profile=ProducerProfile(
            producer_id="stacksense.knowledge",
            producer_version="1.0.0",
            generator_version="1.0.0",
            output_schema_version="1.0.0",
            configuration_fingerprint="1" * 64,
        ),
    )
    report_binding = HandlerProfile(
        slot=WorkSlot(kind=WorkKind.REPORT, template="architecture_analysis"),
        profile=ProducerProfile(
            producer_id="stacksense.reports",
            producer_version="1.0.0",
            generator_version="1.0.0",
            output_schema_version="1.0.0",
            configuration_fingerprint="2" * 64,
        ),
    )
    registrations.append(
        HandlerRegistration(search_binding, _NoopHandler(), _NoopPublicationPort)
    )
    registrations.append(
        HandlerRegistration(report_binding, _NoopHandler(), _NoopPublicationPort)
    )

    registry = WorkHandlerRegistry(tuple(registrations))
    runtime_budgets = budgets().model_copy(
        update={
            "max_executions": 3,
            "retry_seconds": 0.01,
            "retry_max_seconds": 0.1,
        }
    )
    deliv_policy = DeliveryPolicy(
        policy_version="e2e-v1",
        execution_policy_fingerprint=fingerprint("delivery.runtime", runtime_budgets),
        profiles=registry.profiles,
    )

    source_fixture = PublicSourceFixture()

    @contextmanager
    def reader():
        yield PublishedVersionReader(source_fixture, source_fixture.get_analysis)

    publisher = RecordingPublisher()
    worker_id = "e2e-worker@localhost"
    coordinator = DeliveryCoordinator(
        engine=engine,
        registry=registry,
        publisher=publisher,
        policy=deliv_policy,
        budgets=runtime_budgets,
        fleet=FleetManifest(
            queue="fixture.queue",
            deployment_epoch="e2e-epoch",
            workers=(worker_id,),
            admission_approved=True,
        ),
        reader=reader,
        dispatch_enabled=True,
        execution_enabled=True,
    )
    return (
        coordinator,
        publisher,
        worker_id,
        source_fixture,
        limits,
        dataset,
        diagram_source,
    )


def _slots_for(engine, payloads):
    with Session(engine) as session:
        rows = session.scalars(
            select(DeliveryWorkModel).where(
                DeliveryWorkModel.id.in_([p.work_id for p in payloads])
            )
        ).all()
        by_id = {r.id: (r.kind, r.template) for r in rows}
    return [(by_id[p.work_id][0], by_id[p.work_id][1], p) for p in payloads]


def test_four_diagram_overview_priority_concurrent_siblings_and_restart_reads(
    diagram_db,  # noqa: F811
    tmp_path,  # noqa: F811
):
    engine, _, _ = diagram_db
    store_root = tmp_path / "artifacts"
    (
        coordinator,
        publisher,
        worker_id,
        source_fixture,
        limits,
        _dataset,
        diagram_source,
    ) = _build_e2e_harness(engine, store_root)

    coordinator.heartbeat(worker_id, reconciliation=True)
    first_reconcile = coordinator.reconcile()
    assert first_reconcile["discovered"] == 1

    # Overview priority: only system_overview (and search) dispatch; siblings held.
    dispatched = _slots_for(engine, publisher.payloads)
    assert any(
        kind == WorkKind.DIAGRAM.value and tpl == DiagramTemplate.OVERVIEW.value
        for kind, tpl, _ in dispatched
    )
    for sibling in (
        DiagramTemplate.COMPONENT,
        DiagramTemplate.DEPENDENCY,
        DiagramTemplate.DATA_FLOW,
    ):
        assert not any(
            kind == WorkKind.DIAGRAM.value and tpl == sibling.value
            for kind, tpl, _ in dispatched
        )

    overview_payload = next(
        p
        for kind, tpl, p in dispatched
        if kind == WorkKind.DIAGRAM.value and tpl == DiagramTemplate.OVERVIEW.value
    )

    # Capture the initial unpublished backend preview before M1 completes.
    # It uses the same presentation builder, versioned profile and layout
    # runner as the worker; the accepted artifact must preserve these bytes.
    presentation_baseline = {}
    with Session(engine) as session:
        overview_work = session.get(DeliveryWorkModel, overview_payload.work_id)
        assert overview_work is not None
        overview_identity = WorkIdentity.model_validate_json(
            json.dumps(overview_work.identity)
        )
    baseline_scope = CanonicalDiagramScope.from_delivery(overview_identity.scope)
    lock = _portable_runtime_lock()
    baseline_fonts = DiagramFonts()
    try:
        font_digest = baseline_fonts.manifest_digest()
        for template in DiagramTemplate:
            deadline = monotonic() + limits.build_seconds

            class Control:
                def __init__(self, operation_deadline):
                    self.deadline = operation_deadline

                def checkpoint(self):
                    if monotonic() >= self.deadline:
                        raise TimeoutError("diagram_timeout")

                def should_stop(self):
                    return monotonic() >= self.deadline

            control = Control(deadline)
            budget = SourceBudget(limits, deadline, control.checkpoint)
            with diagram_source(budget) as source:
                built = build_from_source(source, baseline_scope, template, budget)
            profile_name = {
                DiagramTemplate.OVERVIEW: "system_overview_v2",
                DiagramTemplate.COMPONENT: "component_architecture_v2",
                DiagramTemplate.DEPENDENCY: "dependency_map_v2",
                DiagramTemplate.DATA_FLOW: "data_flow_v2",
            }[template]
            layout = prepare_layout(
                built,
                baseline_fonts,
                LocalLayoutEngine(limits),
                create_layout_profile(profile_name, lock, font_digest),
                limits,
                deadline,
                control,
            )
            presentation_baseline[template] = (
                built.spec.to_bytes(),
                layout.to_bytes(),
            )
    finally:
        baseline_fonts.close()

    publisher.payloads.clear()
    outcome = coordinator.execute(overview_payload, worker_id)
    if outcome != "completed":
        with Session(engine) as s:
            w = s.get(DeliveryWorkModel, overview_payload.work_id)
            a = s.scalars(select(DeliveryAttemptModel)).all()
            raise AssertionError(
                f"outcome={outcome}, safe_reason={w.safe_reason}, "
                f"attempts={[x.state for x in a]}"
            )

    # Reconcile releases all 3 siblings concurrently.
    coordinator.reconcile()
    sibling_entries = [
        (tpl, p)
        for kind, tpl, p in _slots_for(engine, publisher.payloads)
        if kind == WorkKind.DIAGRAM.value and tpl != DiagramTemplate.OVERVIEW.value
    ]
    assert {tpl for tpl, _ in sibling_entries} == {
        DiagramTemplate.COMPONENT.value,
        DiagramTemplate.DEPENDENCY.value,
        DiagramTemplate.DATA_FLOW.value,
    }
    sibling_payloads = [p for _, p in sibling_entries]
    publisher.payloads.clear()

    # Execute all 3 siblings concurrently (per-project/local admission defers
    # concurrent contenders to admission_wait or transient RETRYING).
    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(
            pool.map(lambda p: coordinator.execute(p, worker_id), sibling_payloads)
        )
    assert all(o in ("completed", "admission_wait", "failed") for o in outcomes)
    # Complete any sibling that deferred via admission_wait / RETRYING.
    for _ in range(8):
        with Session(engine) as session:
            session.query(DeliveryWorkModel).filter(
                DeliveryWorkModel.state == "RETRYING"
            ).update({"next_eligible_at": datetime(2000, 1, 1, tzinfo=UTC)})
            session.commit()
        coordinator.reconcile()
        pending = [
            p
            for kind, tpl, p in _slots_for(engine, publisher.payloads)
            if kind == WorkKind.DIAGRAM.value and tpl != DiagramTemplate.OVERVIEW.value
        ]
        publisher.payloads.clear()
        if not pending:
            break
        for p in pending:
            coordinator.execute(p, worker_id)

    # Reconcile after all four diagram deliveries have completed.
    coordinator.reconcile()

    with Session(engine) as session:
        work_count = session.scalar(select(func.count()).select_from(DeliveryWorkModel))
        attempt_count = session.scalar(
            select(func.count()).select_from(DeliveryAttemptModel)
        )
        gen_count = session.scalar(
            select(func.count()).select_from(DiagramGenerationModel)
        )
    assert gen_count == 4

    # Simulate fresh frontend/API/worker state over the persistent database.
    # The new coordinator reconciles the same published version without adding
    # diagram work; the new service/store reads must not call a layout engine.
    publisher.payloads.clear()
    restarted_coordinator = DeliveryCoordinator(
        engine=coordinator.engine,
        registry=coordinator.registry,
        publisher=publisher,
        policy=coordinator.policy,
        budgets=coordinator.budgets,
        fleet=coordinator.fleet,
        reader=coordinator.reader,
        dispatch_enabled=True,
        execution_enabled=True,
    )
    restarted_coordinator.heartbeat(worker_id, reconciliation=True)
    restarted_coordinator.reconcile()
    restarted_diagrams = [
        (kind, template)
        for kind, template, _payload in _slots_for(engine, publisher.payloads)
        if kind == WorkKind.DIAGRAM.value
    ]
    assert not restarted_diagrams

    # Layout callback MUST NOT be called during reads.
    def _forbid_layout(_base):
        raise AssertionError("Layout engine must never run during artifact reads")

    actor_id = uuid4()
    hdr = source_fixture.header
    doc = source_fixture.document
    version_record = ArchitectureVersionResponse(
        id=hdr.architecture_version_id,
        analysis_id=hdr.analysis_id,
        project_id=hdr.project_id,
        repository_id=hdr.repository_id,
        snapshot_id=hdr.snapshot_id,
        sequence_number=hdr.sequence_number,
        architecture_schema_version=doc.architecture_schema_version,
        ir_schema_version=hdr.ir_schema_version,
        content_digest=doc.content_digest,
        entity_count=len(doc.entities),
        relationship_count=len(doc.relationships),
        evidence_count=len(doc.evidence),
        unresolved_relationship_count=len(doc.unresolved_relationships),
        conflict_count=len(doc.conflicts),
        completeness=_dataset.completeness.model_dump(mode="json"),
        published_at=hdr.published_at,
    )
    recorded: dict[DiagramTemplate, tuple[str, str, str, bytes]] = {}
    for pass_idx in range(2):
        service = DiagramService(
            DiagramQueryRepository(engine),
            DiagramReader(
                LocalGeneratedArtifactStore(
                    DatabaseReadAuthority(
                        engine, limits, actor_id=actor_id, purpose="api"
                    ),
                    limits,
                    store_root=store_root,
                ),
                limits,
            ),
            limits,
            CursorSigner("k1", "0" * 64, limits.cursor_ttl_seconds),
            diagram_source,
            _forbid_layout,
        )
        for template in DiagramTemplate:
            summary = service.summary(
                version_record, template, restarted_coordinator, "OWNER"
            )
            assert summary.availability == "READY"
            assert summary.reference is not None
            gen_id = summary.reference.generation_id
            prepared_diagram = service.prepared(version_record, template, gen_id)
            handle = service.reader.open_exact(
                summary.reference.scope, summary.reference, "svg"
            )
            try:
                svg_bytes = handle.read(limits.max_svg_bytes)
            finally:
                handle.close()
            assert svg_bytes.startswith(b"<svg ")
            entry = (
                str(gen_id),
                str(summary.reference.artifact_id),
                summary.reference.digests.content,
                svg_bytes,
            )
            if pass_idx == 0:
                recorded[template] = entry
            else:
                assert recorded[template] == entry
            assert prepared_diagram.spec.template == template
            assert (
                prepared_diagram.spec.to_bytes() == presentation_baseline[template][0]
            )
            assert (
                prepared_diagram.layout.to_bytes() == presentation_baseline[template][1]
            )
            assert prepared_diagram.spec.profile.builder_version == "1.1.0"
            assert (
                prepared_diagram.layout.profile.id
                == {
                    DiagramTemplate.OVERVIEW: "system_overview_v2",
                    DiagramTemplate.COMPONENT: "component_architecture_v2",
                    DiagramTemplate.DEPENDENCY: "dependency_map_v2",
                    DiagramTemplate.DATA_FLOW: "data_flow_v2",
                }[template]
            )
            assert (
                prepared_diagram.layout.semantic_digest
                == prepared_diagram.spec.semantic_digest
            )
            assert all(
                (node.box.width, node.box.height) == (190000, 76000)
                for node in prepared_diagram.layout.nodes
            )

    # Duplicate reconciliation and reads created zero new work/attempts/generations.
    coordinator.reconcile()
    with Session(engine) as session:
        assert (
            session.scalar(select(func.count()).select_from(DeliveryWorkModel))
            == work_count
        )
        assert (
            session.scalar(select(func.count()).select_from(DeliveryAttemptModel))
            == attempt_count
        )
        assert (
            session.scalar(select(func.count()).select_from(DiagramGenerationModel))
            == gen_count
        )


def test_sibling_failure_isolation_and_retry_without_regenerating_siblings(
    diagram_db,  # noqa: F811
    tmp_path,  # noqa: F811
):
    engine, _, _ = diagram_db
    store_root = tmp_path / "artifacts"
    coordinator, publisher, worker_id, _src, _limits, _ds, _src_fn = _build_e2e_harness(
        engine, store_root, fail_data_flow_once=True
    )
    coordinator.heartbeat(worker_id, reconciliation=True)
    coordinator.reconcile()

    overview_payload = next(
        p
        for kind, tpl, p in _slots_for(engine, publisher.payloads)
        if kind == WorkKind.DIAGRAM.value and tpl == DiagramTemplate.OVERVIEW.value
    )
    publisher.payloads.clear()
    outcome = coordinator.execute(overview_payload, worker_id)
    if outcome != "completed":
        with Session(engine) as s:
            w = s.get(DeliveryWorkModel, overview_payload.work_id)
            a = s.scalars(select(DeliveryAttemptModel)).all()
            raise AssertionError(
                f"outcome={outcome}, safe_reason={w.safe_reason}, "
                f"attempts={[x.state for x in a]}"
            )

    coordinator.reconcile()
    sibling_entries = [
        (tpl, p)
        for kind, tpl, p in _slots_for(engine, publisher.payloads)
        if kind == WorkKind.DIAGRAM.value and tpl != DiagramTemplate.OVERVIEW.value
    ]
    publisher.payloads.clear()

    results = {tpl: coordinator.execute(p, worker_id) for tpl, p in sibling_entries}
    assert results[DiagramTemplate.COMPONENT.value] == "completed"
    assert results[DiagramTemplate.DEPENDENCY.value] == "completed"
    assert results[DiagramTemplate.DATA_FLOW.value] == "failed"

    with Session(engine) as session:
        df_work = session.scalar(
            select(DeliveryWorkModel).where(
                DeliveryWorkModel.template == DiagramTemplate.DATA_FLOW.value
            )
        )
        assert df_work is not None and df_work.state == "RETRYING"

    with Session(engine) as session:
        comp_gen = session.scalar(
            select(DiagramGenerationModel.id).where(
                DiagramGenerationModel.template == DiagramTemplate.COMPONENT.value,
                DiagramGenerationModel.state == "ACCEPTED",
            )
        )
        dep_gen = session.scalar(
            select(DiagramGenerationModel.id).where(
                DiagramGenerationModel.template == DiagramTemplate.DEPENDENCY.value,
                DiagramGenerationModel.state == "ACCEPTED",
            )
        )
        # Force retry eligibility immediately and reconcile.
        session.query(DeliveryWorkModel).filter(
            DeliveryWorkModel.template == DiagramTemplate.DATA_FLOW.value
        ).update({"next_eligible_at": datetime(2000, 1, 1, tzinfo=UTC)})
        session.commit()

    # Report must NOT be dispatched yet.
    coordinator.reconcile()
    assert not any(
        kind == WorkKind.REPORT.value
        for kind, _, _ in _slots_for(engine, publisher.payloads)
    )
    retry_payload = next(
        p
        for _, tpl, p in _slots_for(engine, publisher.payloads)
        if tpl == DiagramTemplate.DATA_FLOW.value
    )
    publisher.payloads.clear()
    assert coordinator.execute(retry_payload, worker_id) == "completed"

    coordinator.reconcile()
    assert any(
        kind == WorkKind.REPORT.value
        for kind, _, _ in _slots_for(engine, publisher.payloads)
    )
    with Session(engine) as session:
        assert (
            session.scalar(
                select(DiagramGenerationModel.id).where(
                    DiagramGenerationModel.template == DiagramTemplate.COMPONENT.value,
                    DiagramGenerationModel.state == "ACCEPTED",
                )
            )
            == comp_gen
        )
        assert (
            session.scalar(
                select(DiagramGenerationModel.id).where(
                    DiagramGenerationModel.template == DiagramTemplate.DEPENDENCY.value,
                    DiagramGenerationModel.state == "ACCEPTED",
                )
            )
            == dep_gen
        )
