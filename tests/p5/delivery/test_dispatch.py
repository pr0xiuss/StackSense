"""Durable intent survives broker errors and duplicate redispatch."""

from datetime import timedelta

from sqlalchemy import select

from backend.platform.delivery.persistence import DeliveryWorkModel as Work
from backend.platform.delivery.repository import SqlAlchemyDeliveryRepository
from tests.p5.delivery.test_rollout import RecordingPublisher, budgets, coordinator


def test_broker_failure_leaves_replayable_queued_intent(delivery_engine):
    publisher = RecordingPublisher(fail=True)
    runtime = coordinator(
        delivery_engine,
        publisher=publisher,
        runtime_budgets=budgets().model_copy(update={"redispatch_seconds": 30.0}),
    )
    runtime.heartbeat("test-worker")
    assert runtime.discover() == 1
    assert runtime.dispatch() == 0
    with runtime.session() as session, session.begin():
        work = session.scalars(
            select(Work).where(Work.kind == "search_projection")
        ).one()
        assert work.state == "QUEUED" and work.executions == 0
        assert work.dispatches == 1
        epoch = work.dispatch_epoch
        assert work.safe_reason == "broker_unavailable"
        work.dispatch_until = SqlAlchemyDeliveryRepository(session).now() - timedelta(
            seconds=1
        )
    publisher.fail = False
    assert runtime.dispatch() == 1
    assert publisher.payloads[0].dispatch_epoch == epoch
    assert runtime.dispatch() == 0


def test_bounded_window_advances_past_unavailable_and_reserved_work(delivery_engine):
    from backend.platform.delivery.model import Eligibility
    from tests.p5.delivery.test_contracts import scope

    runtime = coordinator(
        delivery_engine,
        runtime_budgets=budgets().model_copy(
            update={"max_items": 2, "revisit_seconds": 30.0, "redispatch_seconds": 30.0}
        ),
    )
    with runtime.session() as session, session.begin():
        repo = SqlAlchemyDeliveryRepository(session)
        for _ in range(3):
            repo.ensure_bundle(
                scope(),
                runtime.policy,
                Eligibility.ELIGIBLE,
                revisit_seconds=30.0,
                runtime_profile=runtime.budgets.model_dump(mode="json"),
            )
    runtime.heartbeat("test-worker")
    for _ in range(4):
        runtime.dispatch()
    assert len({p.work_id for p in runtime.publisher.payloads}) == 3


def test_discover_version_creates_exact_bundle_without_backlog_scan(delivery_engine):
    from backend.platform.analysis.architecture.dto import ArchitectureVersionResponse
    from backend.platform.delivery.persistence import DeliveryBundleModel as Bundle
    from tests.p5.delivery.test_source import PublicSourceFixture

    fixture = PublicSourceFixture()
    header = fixture.header
    record = ArchitectureVersionResponse(
        id=header.architecture_version_id,
        analysis_id=header.analysis_id,
        project_id=header.project_id,
        repository_id=header.repository_id,
        snapshot_id=header.snapshot_id,
        sequence_number=header.sequence_number,
        completeness={},
        entity_count=header.counts.entities,
        relationship_count=header.counts.relationships,
        evidence_count=header.counts.evidence,
        unresolved_relationship_count=header.counts.unresolved,
        conflict_count=header.counts.conflicts,
        diagnostic_id=None,
        source_diagnostic_ids=[],
        state="published",
        analyzer_version=header.analyzer_version,
        ir_schema_version=header.ir_schema_version,
        architecture_schema_version=header.architecture_schema_version,
        content_digest=header.content_digest,
        published_at=header.published_at,
    )
    runtime = coordinator(delivery_engine, reader_source=fixture)
    assert runtime.discover_version(record) == 1
    assert runtime.discover_version(record) == 1
    with runtime.session() as session:
        bundles = session.scalars(select(Bundle)).all()
        works = session.scalars(select(Work)).all()
        assert len(bundles) == 1
        assert bundles[0].architecture_version_id == record.id
        assert len(works) == 5  # 4 diagrams + 1 search


def test_execute_delivery_work_triggers_immediate_dispatch(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from backend.platform.delivery.contracts import DeliveryWorkPayload
    from backend.worker import delivery_tasks

    calls = []

    class StubRuntime:
        dispatch_enabled = True

        def execute(self, payload, worker_id):
            calls.append(("execute", payload.work_id, worker_id))
            return "completed"

        def dispatch(self):
            calls.append(("dispatch",))
            return 3

    monkeypatch.setattr(delivery_tasks, "_runtime", lambda: StubRuntime())
    payload = DeliveryWorkPayload(
        contract_version="1.0.0",
        project_id=uuid4(),
        architecture_version_id=uuid4(),
        bundle_id=uuid4(),
        work_id=uuid4(),
        dispatch_epoch=uuid4(),
        correlation_id="delivery:test",
    )
    task_req = SimpleNamespace(request=SimpleNamespace(hostname="worker@host"))
    res = delivery_tasks.execute_delivery_work.run.__func__(
        task_req, **payload.model_dump(mode="json")
    )
    assert res == {"state": "completed"}
    assert calls == [("execute", payload.work_id, "worker@host"), ("dispatch",)]
