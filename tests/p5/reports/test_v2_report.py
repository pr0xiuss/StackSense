"""Unit tests for v2 Architecture Analysis Report and A4-only atlas placement."""

from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from backend.platform.delivery.contracts import DiagramTemplate
from backend.platform.diagrams.contracts import Box, PositionedBox
from backend.platform.reports.configuration import RendererProfile
from backend.platform.reports.contracts import (
    TEMPLATE_NAME,
    TEMPLATE_NAME_V2,
    MetadataSection,
    OverviewSection,
    ProvenanceSection,
    ReportContractError,
)
from backend.platform.reports.pdf import ReportLabPdfRenderer
from backend.platform.reports.preparation import ReportPreparer
from backend.platform.reports.validation import ReportValidator
from tests.p5.reports.conftest import (
    FakeAnalysisLifecycleService,
    FakeArchitectureQueryService,
    FakeDiagramReader,
    sample_work_context,
)


def test_v2_report_structure_and_pdf_render() -> None:
    context, diagrams = sample_work_context()
    preparer = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    spec, _, prepared = preparer.prepare(context)
    assert spec.metadata.template == TEMPLATE_NAME_V2
    assert spec.metadata.schema_version == "2.0.0"
    assert isinstance(spec.sections[0], OverviewSection)
    assert isinstance(spec.sections[-1], ProvenanceSection)

    rendered = ReportLabPdfRenderer().render(prepared, deadline=time.monotonic() + 30.0)
    reader = PdfReader(io.BytesIO(rendered.pdf_bytes))
    assert len(reader.pages) >= 8
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "1. Architecture at a Glance" in text
    assert "2. System Architecture" in text
    assert "3. Component Architecture" in text
    assert "4. Dependencies and Data Flows" in text
    assert "5. Architecture Diagrams" in text
    assert "6. Analysis Diagnostics" in text
    assert "7. Coverage and Limitations" in text
    assert "8. Technical Appendix" in text


def test_v1_report_backward_compatibility() -> None:
    context, diagrams = sample_work_context()
    v1_profile = RendererProfile(
        profile_id="reportlab_dejavu_v1",
        version="1.0.0",
        template_name=TEMPLATE_NAME,
    )
    preparer = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    preparer.profile = v1_profile
    spec, _, prepared = preparer.prepare(context)
    assert spec.metadata.template == TEMPLATE_NAME
    assert spec.metadata.schema_version == "1.0.0"
    assert len(spec.sections) == 6
    assert isinstance(spec.sections[0], MetadataSection)

    rendered = ReportLabPdfRenderer().render(prepared, deadline=time.monotonic() + 30.0)
    assert rendered.page_count >= 5


def test_streaming_c4_digest_matches_canonical_bytes() -> None:
    import hashlib

    from backend.platform.reports.contracts import C4_VERSION
    from backend.platform.reports.model import (
        c4_canonical_bytes,
        c4_canonical_size,
        c4_digest,
    )

    context, diagrams = sample_work_context()
    preparer = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    spec, _, _ = preparer.prepare(context)
    raw = spec.model_dump(mode="python")
    assert c4_canonical_size(raw) == len(c4_canonical_bytes(raw))
    raw.pop("report_spec_digest", None)
    assert (
        c4_digest("ss.report.spec", raw)
        == hashlib.sha256(
            c4_canonical_bytes(["ss.report.spec", C4_VERSION, raw])
        ).hexdigest()
    )


def test_v2_a3_and_atlas_overview_tiling_placement() -> None:
    context, diagrams = sample_work_context()
    preparer = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    spec, _, _ = preparer.prepare(context)

    # Create diagram inputs with scaled bounds to test placement tiers
    scaled_inputs = []
    for d in spec.diagram_inputs:
        if d.template == DiagramTemplate.OVERVIEW:
            b = d.prepared_diagram.layout.bounds.model_copy(
                update={"width": 1_800_000, "height": 900_000}
            )
            lay = d.prepared_diagram.layout.model_copy(update={"bounds": b})
            pd = d.prepared_diagram.model_copy(update={"layout": lay})
            scaled_inputs.append(d.model_copy(update={"prepared_diagram": pd}))
        elif d.template == DiagramTemplate.COMPONENT:
            b = d.prepared_diagram.layout.bounds.model_copy(
                update={"width": 3_600_000, "height": 2_200_000}
            )
            # Spread nodes across four quadrants to trigger multi-tile splitting
            spread_nodes = tuple(
                PositionedBox(
                    id=f"dn:{idx:064d}",
                    box=Box(x=x, y=y, width=120_000, height=60_000),
                )
                for idx, (x, y) in enumerate(
                    [
                        (100_000, 100_000),
                        (3_200_000, 100_000),
                        (100_000, 1_900_000),
                        (3_200_000, 1_900_000),
                    ]
                )
            )
            lay = d.prepared_diagram.layout.model_copy(
                update={"bounds": b, "nodes": spread_nodes}
            )
            pd = d.prepared_diagram.model_copy(update={"layout": lay})
            scaled_inputs.append(d.model_copy(update={"prepared_diagram": pd}))
        else:
            scaled_inputs.append(d)

    placements = preparer._compute_placements(tuple(scaled_inputs), compact=False)

    # All v2 placements must be A4-only (never A3)
    assert all(p.page_size in {"A4_PORTRAIT", "A4_LANDSCAPE"} for p in placements)

    ov_placements = [p for p in placements if p.template == DiagramTemplate.OVERVIEW]
    assert len(ov_placements) >= 1
    assert ov_placements[0].page_size == "A4_LANDSCAPE"

    comp_placements = [p for p in placements if p.template == DiagramTemplate.COMPONENT]
    assert comp_placements[0].slot_id == "overview_page"
    assert comp_placements[0].page_size == "A4_LANDSCAPE"
    assert comp_placements[0].overview_of_template == DiagramTemplate.COMPONENT
    tiles = [p for p in comp_placements if p.slot_id == "tile"]
    assert len(tiles) >= 2
    assert all(t.page_size == "A4_LANDSCAPE" for t in tiles)
    assert all(t.tile_world_rect is not None for t in tiles)


def test_v2_rejects_a3_placement_in_validator() -> None:
    context, diagrams = sample_work_context()
    preparer = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    spec, _, _ = preparer.prepare(context)
    dg = spec.sections[4]
    bad_placement = dg.placements[0].model_copy(
        update={"page_size": "A3_LANDSCAPE", "slot_id": "full_a3_landscape"}
    )
    bad_dg = dg.model_copy(update={"placements": (bad_placement, *dg.placements[1:])})
    bad_sections = list(spec.sections)
    bad_sections[4] = bad_dg
    bad_spec = spec.model_copy(update={"sections": tuple(bad_sections)})
    with pytest.raises(ReportContractError, match="report_a3_disallowed_in_v2"):
        ReportValidator().validate(bad_spec)


def test_v2_metadata_resolution_and_clean_omission() -> None:
    context, diagrams = sample_work_context()

    class FakePlatformGateway:
        def get_manifest(self, project_id, repository_id, snapshot_id):
            return SimpleNamespace(
                project_name="StackSense Core",
                repository_name="stacksense-repo",
                revision_identifier="rev-abc1234",
            )

    preparer_with_meta = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
        platform_gateway=FakePlatformGateway(),
    )
    spec, _, prepared = preparer_with_meta.prepare(context)
    assert spec.metadata.project_name == "StackSense Core"
    assert spec.metadata.repository_name == "stacksense-repo"
    assert spec.metadata.revision_sha == "rev-abc1234"
    assert spec.metadata.display_names_available is True

    rendered = ReportLabPdfRenderer().render(prepared, deadline=time.monotonic() + 30.0)
    reader = PdfReader(io.BytesIO(rendered.pdf_bytes))
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "StackSense Core" in text
    assert "stacksense-repo" in text
    assert "rev-abc1234" in text
    assert "Repository display unavailable" not in text
    assert "Revision: unavailable" not in text
    for page in reader.pages:
        dims = tuple(
            sorted(
                (round(float(page.mediabox.width)), round(float(page.mediabox.height)))
            )
        )
        assert dims == (595, 842)

    # Without platform_gateway, unavailable placeholders must never appear
    preparer_no_meta = ReportPreparer(
        architecture_query=FakeArchitectureQueryService(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    _, _, prepared_no_meta = preparer_no_meta.prepare(context)
    rendered_no_meta = ReportLabPdfRenderer().render(
        prepared_no_meta, deadline=time.monotonic() + 30.0
    )
    text_no_meta = "\n".join(
        page.extract_text()
        for page in PdfReader(io.BytesIO(rendered_no_meta.pdf_bytes)).pages
    )
    assert "Repository display unavailable" not in text_no_meta
    assert "Revision: unavailable" not in text_no_meta


def test_v2_evidence_ids_polarity_and_appendix_paths() -> None:
    context, diagrams = sample_work_context()

    class EvidenceAwareArchQuery(FakeArchitectureQueryService):
        def list_entities(self, *args, **kwargs):
            page = super().list_entities(*args, **kwargs)
            for idx, item in enumerate(page.items):
                if idx == 0:
                    item.evidence_ids = ("ev-1", "ev-2", "ev-1")
            return page

        def list_relationships(self, *args, **kwargs):
            page = super().list_relationships(*args, **kwargs)
            for item in page.items:
                item.evidence_ids = ("ev-1", "ev-2")
            return page

        def list_evidence(self, *args, **kwargs):
            return SimpleNamespace(
                items=[
                    SimpleNamespace(
                        evidence_id="ev-1",
                        polarity="supporting",
                        strength="direct",
                        source_range={"path": "backend/app/main.py", "start_line": 42},
                    ),
                    SimpleNamespace(
                        evidence_id="ev-2",
                        polarity="conflicting",
                        strength="inferred",
                        source_range={
                            "path": "backend/app/worker.py",
                            "start_line": 10,
                        },
                    ),
                ],
                total=2,
                next_cursor=None,
            )

    preparer = ReportPreparer(
        architecture_query=EvidenceAwareArchQuery(),
        analysis_lifecycle=FakeAnalysisLifecycleService(),
        diagram_reader=FakeDiagramReader(diagrams),
    )
    spec, _, prepared = preparer.prepare(context)
    # Verify evidence counts resolved from deduplicated evidence_ids
    df_section = spec.sections[3]
    assert df_section.rows[0].evidence_count == 2
    assert df_section.rows[0].supporting_evidence_count == 1
    assert df_section.rows[0].conflicting_evidence_count == 1

    rendered = ReportLabPdfRenderer().render(prepared, deadline=time.monotonic() + 30.0)
    text = "\n".join(
        page.extract_text() for page in PdfReader(io.BytesIO(rendered.pdf_bytes)).pages
    )
    assert "backend/app/main.py:42" in text
    assert "not recorded" not in text.lower()
