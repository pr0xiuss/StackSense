"""Real Node/ELK local-development layout, not a production sandbox proof."""

import hashlib
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.platform.analysis.architecture.model import (
    ArchitectureEntityKind,
    ArchitectureRelationshipKind,
)
from backend.platform.delivery.contracts import DiagramTemplate
from backend.platform.diagrams import local_layout
from backend.platform.diagrams.builders import BUILDERS
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.export import prepare_layout, svg_bytes
from backend.platform.diagrams.fonts import DiagramFonts
from backend.platform.diagrams.local_layout import LocalLayoutEngine
from tests.p5.diagrams.conftest import empty_parts
from tests.p5.diagrams.test_api import record_for
from tests.p5.diagrams.test_builders import build, data, entity, monorepo, relation
from tests.p5.diagrams.test_c2_consumers import prepared
from tests.p5.diagrams.test_exports import Control


@pytest.mark.parametrize("template", list(DiagramTemplate))
def test_local_layout_builds_real_template_svg(template):
    limits = DiagramLimits()
    built = build(monorepo(), template)
    fonts = DiagramFonts()
    try:
        layout = prepare_layout(
            built,
            fonts,
            LocalLayoutEngine(limits),
            empty_parts(template)[2].profile,
            limits,
            monotonic() + 30,
            Control(),
        )
        assert svg_bytes(built.spec, layout, limits).startswith(b"<svg ")
    finally:
        fonts.close()


def test_overview_rolls_up_detail_without_losing_relationship_members():
    limits = DiagramLimits()
    app = entity(1, ArchitectureEntityKind.APPLICATION)
    controller = entity(2, ArchitectureEntityKind.CONTROLLER)
    service = entity(3, ArchitectureEntityKind.SERVICE)
    endpoint = entity(4, ArchitectureEntityKind.ENDPOINT)
    second_endpoint = entity(5, ArchitectureEntityKind.ENDPOINT)
    source = data(
        (app, controller, service, endpoint, second_endpoint),
        (
            relation(1, app, controller, ArchitectureRelationshipKind.CONTAINS),
            relation(2, controller, endpoint, ArchitectureRelationshipKind.CONTAINS),
            relation(3, app, service, ArchitectureRelationshipKind.CONTAINS),
            relation(4, endpoint, controller, ArchitectureRelationshipKind.ROUTES_TO),
            relation(5, service, controller),
            relation(
                6, controller, second_endpoint, ArchitectureRelationshipKind.CONTAINS
            ),
            relation(
                7, second_endpoint, controller, ArchitectureRelationshipKind.ROUTES_TO
            ),
        ),
    )
    built = BUILDERS[DiagramTemplate.OVERVIEW].build(
        source, limits, local_layout._overview_request(limits)
    )
    assert endpoint.record.id not in {node.entity.id for node in built.spec.nodes}
    assert second_endpoint.record.id not in {
        node.entity.id for node in built.spec.nodes
    }
    assert service.record.id in {
        ref.id for membership in built.catalog.groups for ref in membership.members
    }
    assert len(built.spec.edges) == 2
    assert {m.relationship.id for edge in built.spec.edges for m in edge.members} == {
        relation(
            4, endpoint, controller, ArchitectureRelationshipKind.ROUTES_TO
        ).record.id,
        relation(5, service, controller).record.id,
        relation(
            7, second_endpoint, controller, ArchitectureRelationshipKind.ROUTES_TO
        ).record.id,
    }
    assert sorted(len(edge.members) for edge in built.spec.edges) == [1, 2]
    assert "depth" in built.spec.coverage.reasons
    fonts = DiagramFonts()
    try:
        layout = prepare_layout(
            built,
            fonts,
            LocalLayoutEngine(limits, overview=True),
            empty_parts(DiagramTemplate.OVERVIEW)[2].profile,
            limits,
            monotonic() + 30,
            Control(),
        )
        assert {route.edge_id for route in layout.routes} == {
            edge.id for edge in built.presentation.edges
        }
        assert all(route.sections for route in layout.routes)
    finally:
        fonts.close()


def test_overview_explicit_selection_keeps_deep_services_and_workers():
    limits = DiagramLimits()
    app = entity(1, ArchitectureEntityKind.APPLICATION)
    folder = entity(2, ArchitectureEntityKind.MODULE)
    nested = entity(3, ArchitectureEntityKind.MODULE)
    service = entity(4, ArchitectureEntityKind.SERVICE)
    worker = entity(5, ArchitectureEntityKind.WORKER)
    source = data(
        (app, folder, nested, service, worker),
        (
            relation(1, app, folder, ArchitectureRelationshipKind.CONTAINS),
            relation(2, folder, nested, ArchitectureRelationshipKind.CONTAINS),
            relation(3, nested, service, ArchitectureRelationshipKind.CONTAINS),
            relation(4, nested, worker, ArchitectureRelationshipKind.CONTAINS),
            relation(5, service, worker),
        ),
    )
    request = local_layout._overview_request(
        limits, (app.record.id, service.record.id, worker.record.id)
    )
    built = BUILDERS[DiagramTemplate.OVERVIEW].build(source, limits, request)
    represented = {node.entity.id for node in built.spec.nodes} | {
        ref.id for membership in built.catalog.groups for ref in membership.members
    }
    assert {app.record.id, service.record.id, worker.record.id} <= represented
    assert relation(5, service, worker).record.id in {
        member.relationship.id for edge in built.spec.edges for member in edge.members
    }


def test_large_overview_selection_is_bounded_balanced_and_deterministic():
    services = [("service", uuid4()) for _ in range(150)]
    applications = [("application", uuid4()) for _ in range(3)]
    databases = [("database", uuid4()) for _ in range(2)]
    candidates = services + applications + databases
    chosen = local_layout._select_overview_ids(candidates, 100)
    assert len(chosen) == 100
    assert chosen == local_layout._select_overview_ids(list(reversed(candidates)), 100)
    assert {item[1] for item in applications + databases} <= set(chosen)


def test_cache_is_scoped_by_project_version_digest_and_template(monkeypatch):
    value = prepared(DiagramTemplate.OVERVIEW)
    record = record_for(value)
    key = (
        hashlib.sha256(b"not-used").hexdigest(),
        str(record.project_id),
        str(record.id),
        record.content_digest,
        "system_overview",
    )
    monkeypatch.setattr(
        local_layout,
        "_CACHE",
        local_layout.OrderedDict(
            {
                key: (value.spec, value.layout, b"<svg/>", 6),
            }
        ),
    )
    spec, layout, svg = local_layout.render_local_diagram(
        record, DiagramTemplate.OVERVIEW, "not-used"
    )
    assert (spec, layout, svg) == (value.spec, value.layout, b"<svg/>")

    from backend.platform.diagrams import query

    def reject_miss(*args, **kwargs):
        raise RuntimeError("cache miss")

    monkeypatch.setattr(query, "canonical_read_source", reject_miss)
    with pytest.raises(RuntimeError, match="cache miss"):
        local_layout.render_local_diagram(
            record.model_copy(update={"content_digest": "0" * 64}),
            DiagramTemplate.OVERVIEW,
            "not-used",
        )
    with pytest.raises(RuntimeError, match="cache miss"):
        local_layout.render_local_diagram(
            record, DiagramTemplate.DEPENDENCY, "not-used"
        )
    with pytest.raises(RuntimeError, match="cache miss"):
        local_layout.render_local_diagram(record, DiagramTemplate.OVERVIEW, "other-db")
    for changed in (
        record.model_copy(update={"project_id": uuid4()}),
        record.model_copy(update={"id": uuid4()}),
    ):
        with pytest.raises(RuntimeError, match="cache miss"):
            local_layout.render_local_diagram(
                changed, DiagramTemplate.OVERVIEW, "not-used"
            )


def test_spec_only_does_not_invoke_layout_and_forwards_the_view(monkeypatch):
    value = prepared(DiagramTemplate.OVERVIEW)
    record = record_for(value)
    view = local_layout._overview_request(DiagramLimits(), (uuid4(),))
    captured = []

    def fake_builder(*args):
        captured.append(args)
        return SimpleNamespace(spec=value.spec)

    monkeypatch.setattr(local_layout, "_build_local_model", fake_builder)
    monkeypatch.setattr(
        local_layout.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("ELK must not run"),
    )
    assert (
        local_layout.build_local_spec(record, DiagramTemplate.OVERVIEW, "unused", view)
        == value.spec
    )
    assert captured[0][-1] == view


@pytest.mark.parametrize("template", list(DiagramTemplate))
def test_preview_and_authoritative_pipeline_produce_identical_geometry(
    monkeypatch, template
):
    from contextlib import contextmanager

    from backend.platform.diagrams.export import prepare_diagram
    from backend.platform.diagrams.layout import (
        TEMPLATE_LAYOUT_PROFILES,
        create_layout_profile,
    )

    class _DatasetSource:
        def __init__(self, dataset):
            self._dataset = dataset

        def header(self, _scope, _budget):
            return self._dataset.completeness

        def scan(self, collection, _scope, _budget):
            return iter(getattr(self._dataset, collection))

    from backend.platform.diagrams.service import canonical_scope

    record = record_for(prepared(template))
    limits = local_layout._active_limits()
    scope = canonical_scope(record)
    source_data = monorepo().model_copy(update={"scope": scope})
    adapter = _DatasetSource(source_data)

    @contextmanager
    def fake_source(_database_url, _budget):
        yield adapter

    monkeypatch.setattr(
        "backend.platform.diagrams.query.canonical_read_source", fake_source
    )
    preview_spec, preview_layout, preview_svg = local_layout.render_local_diagram(
        record, template, "memory://test"
    )
    fonts = DiagramFonts()
    try:
        profile = create_layout_profile(
            TEMPLATE_LAYOUT_PROFILES[template],
            local_layout._local_runtime_lock(),
            fonts.manifest_digest(),
        )
    finally:
        fonts.close()
    built, prod_layout = prepare_diagram(
        adapter,
        source_data.scope,
        template,
        LocalLayoutEngine(limits),
        profile,
        limits,
        monotonic() + 30,
        Control(),
    )
    assert preview_spec == built.spec
    assert preview_layout.presentation == prod_layout.presentation
    assert preview_layout.nodes == prod_layout.nodes
    assert preview_layout.groups == prod_layout.groups
    assert preview_layout.routes == prod_layout.routes
    assert preview_layout.bounds == prod_layout.bounds
    assert [
        (lbl.owner_id, lbl.box, lbl.display_text) for lbl in preview_layout.labels
    ] == [(lbl.owner_id, lbl.box, lbl.display_text) for lbl in prod_layout.labels]
    assert preview_svg == svg_bytes(built.spec, prod_layout, limits)
