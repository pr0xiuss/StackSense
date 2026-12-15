"""Presentation-version and per-template layout-profile regressions."""

from types import SimpleNamespace
from uuid import uuid4

from backend.platform.analysis.architecture.model import (
    ArchitectureFactStatus as Status,
)
from backend.platform.analysis.architecture.model import (
    ArchitectureRelationshipKind as RelationshipKind,
)
from backend.platform.delivery.contracts import DiagramTemplate
from backend.platform.diagrams import profiles as runtime_profiles
from backend.platform.diagrams.contracts import (
    PresentationEdge,
    PresentationStatusCount,
    RelationshipRef,
)
from backend.platform.diagrams.layout import (
    LockedFile,
    create_layout_profile,
    layout_profile_options,
)
from backend.platform.diagrams.presentation import PRESENTATION_FINGERPRINT
from tests.p5.diagrams.test_builders import build, monorepo


def test_template_profiles_are_versioned_and_have_distinct_fingerprints():
    runtime = SimpleNamespace(
        files=(LockedFile(path="layout_runtime", sha256="a" * 64),)
    )
    font_digest = "b" * 64
    names = (
        "system_overview_v2",
        "component_architecture_v2",
        "dependency_map_v2",
        "data_flow_v2",
    )
    profiles = tuple(
        create_layout_profile(name, runtime, font_digest) for name in names
    )
    assert tuple(profile.id for profile in profiles) == names
    assert len({profile.fingerprint for profile in profiles}) == 4
    assert all(profile.version == "1.0.0" for profile in profiles)


def test_profiles_match_compact_node_dimensions_and_unconstrained_stress_layout():
    for name in (
        "system_overview_v2",
        "component_architecture_v2",
        "dependency_map_v2",
        "data_flow_v2",
    ):
        options = layout_profile_options(name)
        assert (options["node_width"], options["node_height"]) == (190000, 76000)
    dependency = layout_profile_options("dependency_map_v2")
    assert dependency["algorithm"] == "stress"
    assert dependency["direction"] is None
    assert dependency["node_spacing"] == 90000
    assert dependency["layer_spacing"] == 300000


def test_delivery_policy_includes_registered_presentation_fingerprint(monkeypatch):
    config = runtime_profiles.build_diagram_deployment_config(cursor_secret="a" * 64)
    runtime = SimpleNamespace(
        files=(LockedFile(path="layout_runtime", sha256="a" * 64),)
    )
    monkeypatch.setattr(runtime_profiles, "_portable_runtime_lock", lambda: runtime)
    monkeypatch.setattr(
        runtime_profiles.DiagramFonts,
        "manifest_digest",
        lambda self: "b" * 64,
    )
    policy = runtime_profiles.build_delivery_policy(
        diagram_config=config,
        runtime_mode="portable",
        budgets=runtime_profiles.default_runtime_budgets(),
    )

    expected = config.fingerprint(
        {
            "layout_runtime": "a" * 64,
            "font_manifest": "b" * 64,
            "diagram_presentation": PRESENTATION_FINGERPRINT,
        }
    )
    diagram_profiles = [
        item.profile.configuration_fingerprint
        for item in policy.profiles
        if item.slot.kind.value == "diagram"
    ]
    assert diagram_profiles == [expected] * 4


def test_display_projection_preserves_members_and_reverses_only_static_consumes():
    for template in DiagramTemplate:
        built = build(monorepo(), template)
        canonical = {
            member.relationship.id: (edge, member)
            for edge in built.spec.edges
            for member in edge.members
        }
        displayed = {
            ref.id: edge for edge in built.presentation.edges for ref in edge.members
        }
        hidden = {ref.id for ref in built.presentation.hidden_relationships}
        assert set(displayed) | hidden == set(canonical)
        assert not (set(displayed) & hidden)

        for ref_id, edge in displayed.items():
            original, member = canonical[ref_id]
            assert sum(item.count for item in edge.statuses) == len(edge.members)
            expected = (
                (original.target_visual_id, original.source_visual_id)
                if (
                    template == DiagramTemplate.DATA_FLOW
                    and member.kind.value == "consumes"
                )
                else (original.source_visual_id, original.target_visual_id)
            )
            assert (edge.source_visual_id, edge.target_visual_id) == expected
            assert edge.direction == (
                "reversed_consumes"
                if (
                    template == DiagramTemplate.DATA_FLOW
                    and member.kind.value == "consumes"
                )
                else "canonical"
            )
            status_counts = {item.status: item.count for item in edge.statuses}
            assert status_counts[member.status] >= 1


def test_mixed_status_presentation_summary_round_trips_in_c2_order():
    edge = PresentationEdge(
        id="dpe:" + "a" * 64,
        source_visual_id="dn:" + "b" * 64,
        target_visual_id="dn:" + "c" * 64,
        kind=RelationshipKind.USES,
        direction="canonical",
        members=(
            RelationshipRef(
                id=uuid4(),
                logical_id="relationship:confirmed",
                record_type="relationship",
            ),
            RelationshipRef(
                id=uuid4(),
                logical_id="relationship:conflicting",
                record_type="relationship",
            ),
        ),
        label="uses (2) · mixed",
        statuses=(
            PresentationStatusCount(status=Status.CONFIRMED, count=1),
            PresentationStatusCount(status=Status.CONFLICTING, count=1),
        ),
        mixed_status=True,
    )

    decoded = PresentationEdge.from_bytes(edge.to_bytes(), max_bytes=4096)

    assert decoded.statuses == edge.statuses


def test_portable_delivery_coordinator_syncs_diagram_policy_and_sibling_concurrency():
    from backend.platform.config import Settings
    from backend.platform.delivery.contracts import (
        HandlerProfile,
        ProducerProfile,
        WorkKind,
        WorkSlot,
    )
    from backend.platform.delivery.dependencies import build_delivery_coordinator
    from backend.platform.delivery.registry import (
        HandlerRegistration,
        WorkHandlerRegistry,
    )
    from backend.platform.delivery.service import FleetManifest

    budgets = runtime_profiles.default_runtime_budgets()
    assert budgets.per_project_running == 3

    stale_env = runtime_profiles.generate_profile_env(
        "local_dev", cursor_secret="a" * 64
    )
    live_fp = "f" * 64
    live_regs = tuple(
        HandlerRegistration(
            binding=HandlerProfile(
                slot=WorkSlot(kind=WorkKind.DIAGRAM, template=t),
                profile=ProducerProfile(
                    producer_id="stacksense.diagrams",
                    producer_version="1.0.0",
                    generator_version="1.0.0",
                    output_schema_version="1.0.0",
                    configuration_fingerprint=live_fp,
                ),
            ),
            publication_factory=lambda *args, **kwargs: None,
            handler=SimpleNamespace(execute=lambda _ctx: None),
        )
        for t in DiagramTemplate
    )
    registry = WorkHandlerRegistry(live_regs)
    base_settings = Settings()
    settings = Settings(
        diagram_runtime_mode="portable",
        diagram_enabled=True,
        diagram_operational_approval=True,
        delivery_dispatch_enabled=True,
        delivery_runtime_json=budgets.model_dump_json(),
        delivery_policy_json=stale_env["DELIVERY_POLICY_JSON"],
        delivery_fleet_json=FleetManifest(
            queue=base_settings.analysis_queue_name,
            deployment_epoch="epoch-1",
            workers=("w1",),
            admission_approved=True,
        ).model_dump_json(),
    )
    coord = build_delivery_coordinator(
        SimpleNamespace(), settings, SimpleNamespace(), registry=registry
    )
    assert coord is not None
    for profile in coord.policy.profiles:
        if profile.slot.kind == WorkKind.DIAGRAM:
            assert profile.profile.configuration_fingerprint == live_fp
            assert coord.registry.resolve(profile) is not None
