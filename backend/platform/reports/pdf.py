"""Provider-free PDF rendering of validated C4 and unchanged C2 vectors."""

from __future__ import annotations

import hashlib
import io
import unicodedata
from collections import Counter
from time import monotonic
from typing import Any
from xml.sax.saxutils import escape

from pypdf import PdfReader
from pypdf.generic import ContentStream, IndirectObject, StreamObject
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import A3, A4, landscape  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Paragraph,
    Table,
    TableStyle,
)

from backend.platform.delivery.contracts import ExecutionControl
from backend.platform.reports.configuration import ReportLimits
from backend.platform.reports.contracts import (
    TEMPLATE_NAME_V2,
    ComponentArchitectureSection,
    CoverageSection,
    DependenciesFlowsSection,
    DiagnosticsSection,
    DiagramsSection,
    InventorySection,
    OverviewSection,
    PreparedReport,
    ProvenanceSection,
    RenderedReport,
    ReportContractError,
    ReportSourceRef,
    ReportSpec,
    SystemArchitectureSection,
)
from backend.platform.reports.validation import ReportValidator


def register_dejavu_fonts(assets: tuple[tuple[str, str, bytes], ...]) -> None:
    expected = {
        "DejaVuSans.ttf": (
            "7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954"
        ),
        "DejaVuSans-Bold.ttf": (
            "e6476c1b80502924294eed40894c5b18e06c181444ca953e5334262df9c27724"
        ),
    }
    if {name: sha for name, sha, _ in assets} != expected:
        raise ReportContractError("report_font_integrity")
    for name, sha, data in sorted(assets):
        if hashlib.sha256(data).hexdigest() != sha:
            raise ReportContractError("report_font_integrity")
        font_name = "DejaVuSans-Bold" if "Bold" in name else "DejaVuSans"
        # Register from the exact pinned bytes; never fall back to a host font.
        pdfmetrics.registerFont(TTFont(font_name, io.BytesIO(data)))


class DeterministicCanvas(canvas.Canvas):  # type: ignore[misc]
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.update(invariant=1, pageCompression=1)
        super().__init__(*args, **kwargs)


class ReportLabPdfRenderer:
    def __init__(self, limits: ReportLimits | None = None) -> None:
        self.limits = limits or ReportLimits()

    def render(
        self,
        prepared: PreparedReport,
        deadline: float,
        control: ExecutionControl | None = None,
    ) -> RenderedReport:
        def checkpoint() -> None:
            if control:
                control.checkpoint()
            if monotonic() >= deadline:
                raise TimeoutError("report_timeout")

        checkpoint()
        if not isinstance(prepared, PreparedReport):
            prepared = PreparedReport.model_validate(prepared)
        spec = (
            prepared.spec
            if isinstance(prepared.spec, ReportSpec)
            else ReportSpec.model_validate(prepared.spec)
        )
        ReportValidator(self.limits).validate(spec)
        register_dejavu_fonts(prepared.font_assets)
        out = io.BytesIO()
        c = DeterministicCanvas(out, pagesize=A4)
        c.setTitle("StackSense Architecture Analysis Report")
        c.setAuthor("StackSense")
        c.setSubject("C4:" + spec.report_spec_digest)
        style = ParagraphStyle(
            "body",
            fontName="DejaVuSans",
            fontSize=9,
            leading=12,
            splitLongWords=True,
            spaceAfter=6,
        )

        def text(value: object) -> str:
            return self._escape_text(value)

        if spec.metadata.template == TEMPLATE_NAME_V2:
            self._render_v2(c, spec, checkpoint, text)
        else:
            self._render_v1(c, spec, style, checkpoint, text)
        checkpoint()
        c.save()
        data = out.getvalue()
        checkpoint()
        pages_count = self._validate_rendered_pdf(data, spec)
        return RenderedReport(
            pdf_bytes=data,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            page_count=pages_count,
            report_spec_digest=spec.report_spec_digest,
            renderer_profile_digest=prepared.renderer_profile_digest,
            validation_version="1.0.0",
        )

    def _escape_text(self, value: object) -> str:
        raw = str(value)
        if len(raw.encode("utf-8")) > self.limits.max_text_field_bytes:
            raise ReportContractError("report_limit_exceeded")
        cmap = pdfmetrics.getFont("DejaVuSans").face.charWidths
        displayed = []
        for char in raw:
            n = ord(char)
            supported = (
                (32 <= n <= 0x24F or 0x300 <= n <= 0x52F)
                and n in cmap
                and unicodedata.bidirectional(char)
                not in {
                    "R",
                    "AL",
                    "RLE",
                    "RLO",
                    "LRE",
                    "LRO",
                    "PDF",
                    "RLI",
                    "LRI",
                    "FSI",
                    "PDI",
                }
            )
            displayed.append(char if supported or char in "\n\t" else f"[U+{n:04X}]")
        return escape("".join(displayed)).replace("\n", "<br/>").replace("\t", "    ")

    def _render_v1(
        self,
        c: Any,
        spec: ReportSpec,
        style: ParagraphStyle,
        checkpoint: Any,
        text: Any,
    ) -> None:
        y = A4[1] - 36
        page_count = 1

        def new_page(size: tuple[float, float] = A4) -> None:
            nonlocal y, page_count
            checkpoint()
            c.setFont("DejaVuSans", 8)
            c.drawString(36, 20, f"StackSense | {page_count}")
            c.showPage()
            page_count += 1
            if page_count > self.limits.max_pdf_pages:
                raise ReportContractError("report_limit_exceeded")
            c.setPageSize(size)
            y = size[1] - 36

        def paragraph(value: object, heading: bool = False) -> None:
            nonlocal y
            checkpoint()
            s = (
                ParagraphStyle(
                    "heading",
                    parent=style,
                    fontName="DejaVuSans-Bold",
                    fontSize=14,
                    leading=18,
                )
                if heading
                else style
            )
            pending = [Paragraph(text(value), s)]
            while pending:
                checkpoint()
                p = pending.pop(0)
                _, h = p.wrap(A4[0] - 72, A4[1] - 72)
                if h > y - 36:
                    parts = p.split(A4[0] - 72, max(0, y - 36))
                    if not parts:
                        new_page()
                        pending.insert(0, p)
                        continue
                    first, *rest = parts
                    _, used = first.wrap(A4[0] - 72, y - 36)
                    first.drawOn(c, 36, y - used)
                    new_page()
                    pending = rest + pending
                else:
                    p.drawOn(c, 36, y - h)
                    y -= h + 6

        def section(title: str, key: str, first: bool = False) -> None:
            if not first:
                new_page()
            c.bookmarkPage(key)
            c.addOutlineEntry(title, key, level=0)
            paragraph(title, True)

        def fields(value: Any) -> str:
            def compact(item: Any) -> str:
                if isinstance(item, tuple):
                    return " / ".join(compact(value) for value in item)
                if isinstance(item, dict):
                    return ", ".join(
                        f"{key.replace('_', ' ')}={compact(value)}"
                        for key, value in item.items()
                    )
                return str(item)

            return "; ".join(
                f"{key.replace('_', ' ')}: {compact(item)}"
                for key, item in value.model_dump(
                    mode="python", exclude_none=True
                ).items()
            )

        def source_ref(value: ReportSourceRef) -> str:
            data = value.model_dump(mode="python", exclude_none=True)
            location = data.get("path", "not recorded")
            if data.get("line") is not None:
                location += f":{data['line']}"
            parts = [
                str(data.get("source_kind", "source")),
                str(data.get("source_record_type", "record")),
            ]
            if data.get("logical_id"):
                parts.append(f"logical ID {data['logical_id']}")
            if data.get("source_fact_key"):
                parts.append(f"fact {data['source_fact_key']}")
            parts.append(f"location {location}")
            return " | ".join(parts)

        def counts(values: tuple[tuple[str, int], ...]) -> str:
            return "; ".join(f"{kind}: {count}" for kind, count in values)

        section("StackSense Architecture Analysis Report", "metadata", True)
        paragraph(
            "Deterministic static report — not runtime verification "
            "or a security assessment."
        )
        paragraph(f"Report ID: {spec.metadata.report_id}")
        paragraph(f"Captured at: {spec.metadata.captured_at.isoformat()}")
        paragraph(
            "Repository display: "
            + (
                f"{spec.metadata.project_name or 'unavailable'} / "
                f"{spec.metadata.repository_name or 'unavailable'}"
                if spec.metadata.display_names_available
                else "unavailable in the immutable source snapshot"
            )
        )
        paragraph(f"Revision: {spec.metadata.revision_sha or 'unavailable'}")
        paragraph(f"Source snapshot digest: {spec.metadata.source_snapshot_digest}")
        paragraph("Exact source scope", True)
        for key, value in spec.metadata.scope.model_dump(mode="python").items():
            paragraph(f"{key.replace('_',' ')}: {value}")
        paragraph("Producer profile: " + fields(spec.metadata.profile.profile))
        section("1. Architecture Inventory & Boundaries", "inventory")
        inv = next(s for s in spec.sections if isinstance(s, InventorySection))
        paragraph(f"Counts by kind: {counts(inv.counts_by_kind)}")
        paragraph(f"Counts by status: {counts(inv.counts_by_status)}")
        paragraph(
            "Relationship counts by kind: " + counts(inv.relationship_counts_by_kind)
        )
        paragraph(f"Selected: {inv.selected_count}; omitted: {inv.omitted_count}")
        for ref in (*inv.selected_entities, *inv.selected_relationships):
            paragraph(source_ref(ref))
        diagrams = next(s for s in spec.sections if isinstance(s, DiagramsSection))
        inputs = {d.template: d for d in spec.diagram_inputs}
        pages = sorted({p.page_index for p in diagrams.placements})
        for index in pages:
            placements = [p for p in diagrams.placements if p.page_index == index]
            size = landscape(A4) if placements[0].slot_id == "full_landscape" else A4
            new_page(size)
            if index == pages[0]:
                c.bookmarkPage("diagrams")
                c.addOutlineEntry("2. Architecture Diagrams", "diagrams", level=0)
            c.setFont("DejaVuSans-Bold", 12)
            c.drawString(36, size[1] - 30, "2. Architecture Diagrams")
            for p in placements:
                checkpoint()
                d = inputs[p.template]
                x0, y0, x1, y1 = (v / 1000 for v in p.clip_rect)
                c.setFont("DejaVuSans", 8)
                title = p.caption + (
                    f" — tile {p.tile_row},{p.tile_column}"
                    if p.tile_row is not None
                    else ""
                )
                c.drawString(x0, y1 + 10, title)
                c.saveState()
                clip = c.beginPath()
                clip.rect(x0, y0, x1 - x0, y1 - y0)
                c.clipPath(clip, stroke=0)
                scale = p.scale_numerator / p.scale_denominator / 1000
                c.transform(
                    scale,
                    0,
                    0,
                    -scale,
                    p.translation_mpt_x / 1000,
                    y1 + (p.translation_mpt_y - p.clip_rect[1]) / 1000,
                )
                c.addLiteral(f"/SS_{d.template.value} BMC")
                self._draw_vectors(c, d.prepared_diagram.layout, checkpoint)
                c.addLiteral("EMC")
                c.restoreState()
                caption = Paragraph(
                    text(
                        f"View: {d.coverage.view_state}; exact generation: "
                        f"{d.receipt.accepted.reference.generation_id}"
                    ),
                    ParagraphStyle(
                        "caption", fontName="DejaVuSans", fontSize=7, leading=9
                    ),
                )
                _, caption_height = caption.wrap(x1 - x0, 50)
                caption.drawOn(c, x0, y0 - 8 - caption_height)
        section("3. Authoritative Analysis Diagnostics", "diagnostics")
        ds = next(s for s in spec.sections if isinstance(s, DiagnosticsSection))
        if not ds.diagnostics:
            paragraph(ds.empty_disclaimer)
        for diagnostic in ds.diagnostics:
            paragraph(
                f"{diagnostic.severity.upper()} | {diagnostic.code} | "
                f"{diagnostic.stage}",
                False,
            )
            paragraph(
                diagnostic.message
                if diagnostic.withheld_reason is None
                else f"Message withheld: {diagnostic.withheld_reason}"
            )
            paragraph(
                f"ID {diagnostic.diagnostic_id} | "
                f"category {diagnostic.category} | scope {diagnostic.scope}"
            )
            paragraph(
                f"Created {diagnostic.created_at.isoformat()} | "
                f"retryability {diagnostic.retryability}"
            )
            paragraph("Source: " + source_ref(diagnostic.source_ref))
            for evidence in diagnostic.evidence_refs:
                paragraph("Evidence: " + source_ref(evidence))
        section("4. Coverage, Uncertainty & Limitations", "coverage")
        cv = next(s for s in spec.sections if isinstance(s, CoverageSection))
        paragraph(f"Entities: {cv.coverage.total_entities}")
        paragraph(f"Relationships: {cv.coverage.total_relationships}")
        paragraph(f"Evidence records: {cv.coverage.total_evidence}")
        paragraph(f"Unresolved findings: {cv.coverage.total_unresolved}")
        paragraph(f"Conflicts: {cv.coverage.total_conflicts}")
        paragraph(f"Analysis status: {cv.coverage.analysis_status}")
        if cv.coverage.persisted_coverage is not None:
            persisted = cv.coverage.persisted_coverage
            paragraph(
                "File coverage: "
                f"analyzed {persisted.analyzed_files_count}; "
                f"unsupported {persisted.unsupported_files_count}; "
                f"failed {persisted.failed_files_count}; "
                f"excluded {persisted.excluded_files_count}; "
                f"partial {persisted.is_partial}"
            )
        paragraph(
            "Report selection: "
            f"inventory {cv.coverage.selected_inventory_count} selected / "
            f"{cv.coverage.omitted_inventory_count} omitted; "
            f"diagnostics {cv.coverage.selected_diagnostic_count} selected / "
            f"{cv.coverage.omitted_diagnostic_count} omitted; "
            f"source references {cv.coverage.selected_reference_count} selected / "
            f"{cv.coverage.omitted_reference_count} omitted."
        )
        if cv.coverage.limitation_codes:
            paragraph(
                "Recorded limitations: " + ", ".join(cv.coverage.limitation_codes)
            )
        paragraph(
            "UNKNOWN and unavailable values are not zero or complete. "
            "Findings retain canonical uncertainty and conflict; static source "
            "references do not prove runtime behavior."
        )
        paragraph(
            "Unsupported glyphs/scripts are visibly escaped as [U+XXXX]; "
            "original Unicode remains in the immutable specification."
        )
        for d in spec.diagram_inputs:
            paragraph(d.template.value, True)
            paragraph(
                f"View {d.coverage.view_state}; "
                f"source partial {d.coverage.source_partial}; "
                f"selection bounded {d.coverage.selection_bounded}; "
                f"scan exhausted {d.coverage.scan_exhausted}"
            )
            paragraph("Source completeness: " + fields(d.coverage.source_completeness))
            for count in d.coverage.counts:
                paragraph(fields(count))
            paragraph("Coverage reasons: " + ", ".join(d.coverage.reasons))
            for item in d.prepared_diagram.spec.legend:
                paragraph("Legend: " + fields(item))
            for limitation in d.prepared_diagram.layout.limitations:
                paragraph(limitation)
        section("5. Provenance, Licenses & Appendix", "provenance")
        pr = next(s for s in spec.sections if isinstance(s, ProvenanceSection))
        paragraph("Report spec digest: " + spec.report_spec_digest)
        paragraph("Source snapshot digest: " + pr.source_snapshot_digest)
        paragraph("Selection policy: " + pr.selection_policy)
        paragraph("Font licenses: " + ", ".join(pr.font_licenses))
        for receipt in pr.diagram_receipts:
            diagram_ref = receipt.accepted.reference
            paragraph(str(diagram_ref.binding.slot.template), True)
            paragraph(
                f"Receipt: {receipt.receipt_id}; same exact source scope as the "
                "cover (validated)"
            )
            for key in (
                "resource_id",
                "generation_id",
                "artifact_id",
                "candidate_id",
                "input_fingerprint",
                "size_bytes",
            ):
                paragraph(f"{key.replace('_',' ')}: {getattr(diagram_ref,key)}")
            paragraph("Digests: " + fields(diagram_ref.digests))
            paragraph("Profile: " + fields(diagram_ref.binding.profile))
        for provenance_ref in pr.source_refs:
            paragraph(source_ref(provenance_ref))
        paragraph("Bundled font-license notice digest", True)
        paragraph(
            "The immutable C4 input records the complete bundled license notice. "
            "Its SHA-256 is "
            + hashlib.sha256(pr.font_license_notice.encode("utf-8")).hexdigest()
            + "."
        )
        c.setFont("DejaVuSans", 8)
        c.drawString(36, 20, f"StackSense | {page_count}")

    def _render_v2(
        self,
        c: Any,
        spec: ReportSpec,
        checkpoint: Any,
        text: Any,
    ) -> None:
        """Render the redesigned 8-section user-facing Architecture Analysis Report."""
        margin_x = 40.0
        top_margin = 52.0
        bottom_margin = 44.0
        page_w, page_h = A4
        y = page_h - top_margin
        page_count = 1

        navy = colors.HexColor("#0F172A")
        slate = colors.HexColor("#1E293B")
        muted = colors.HexColor("#475569")
        accent = colors.HexColor("#1D4ED8")
        border = colors.HexColor("#CBD5E1")
        header_bg = colors.HexColor("#EFF6FF")
        row_alt = colors.HexColor("#F8FAFC")
        card_bg = colors.HexColor("#F1F5F9")

        body_style = ParagraphStyle(
            "v2_body",
            fontName="DejaVuSans",
            fontSize=9,
            leading=13,
            textColor=slate,
            splitLongWords=True,
            spaceAfter=4,
        )
        muted_style = ParagraphStyle(
            "v2_muted",
            parent=body_style,
            fontSize=8,
            leading=11,
            textColor=muted,
        )
        h1_style = ParagraphStyle(
            "v2_h1",
            fontName="DejaVuSans-Bold",
            fontSize=15,
            leading=20,
            textColor=navy,
            spaceAfter=6,
        )
        h2_style = ParagraphStyle(
            "v2_h2",
            fontName="DejaVuSans-Bold",
            fontSize=11,
            leading=15,
            textColor=navy,
            spaceBefore=6,
            spaceAfter=4,
        )
        tbl_hdr_style = ParagraphStyle(
            "v2_th",
            fontName="DejaVuSans-Bold",
            fontSize=8,
            leading=10.5,
            textColor=navy,
            splitLongWords=True,
        )
        tbl_cell_style = ParagraphStyle(
            "v2_td",
            fontName="DejaVuSans",
            fontSize=8,
            leading=10.5,
            textColor=slate,
            splitLongWords=True,
        )
        mono_cell_style = ParagraphStyle(
            "v2_mono",
            fontName="DejaVuSans",
            fontSize=7,
            leading=9.5,
            textColor=slate,
            splitLongWords=True,
        )

        has_display_names = bool(
            spec.metadata.display_names_available
            and (spec.metadata.project_name or spec.metadata.repository_name)
        )
        repo_label = (
            f"{spec.metadata.project_name or 'Project'} / "
            f"{spec.metadata.repository_name or 'Repository'}"
            if has_display_names
            else "Architecture Analysis"
        )
        header_right = (
            repo_label
            if has_display_names
            else f"Version {str(spec.metadata.scope.architecture_version_id)[:8]}"
        )

        def fmt_ev(row: Any) -> str:
            if not getattr(row, "evidence_available", True):
                return "Unavailable"
            total_ev = int(getattr(row, "evidence_count", 0) or 0)
            conf_ev = int(getattr(row, "conflicting_evidence_count", 0) or 0)
            supp_ev = int(getattr(row, "supporting_evidence_count", 0) or 0)
            if conf_ev > 0:
                return f"{total_ev} ({supp_ev}S/{conf_ev}C)"
            return str(total_ev)

        def draw_chrome(is_cover: bool = False) -> None:
            c.saveState()
            c.setFont("DejaVuSans", 7.5)
            c.setFillColor(muted)
            if not is_cover:
                c.drawString(
                    margin_x, page_h - 26, "StackSense Architecture Analysis Report"
                )
                c.drawRightString(page_w - margin_x, page_h - 26, header_right)
                c.setStrokeColor(border)
                c.setLineWidth(0.5)
                c.line(margin_x, page_h - 32, page_w - margin_x, page_h - 32)
            c.setStrokeColor(border)
            c.setLineWidth(0.5)
            c.line(margin_x, 28, page_w - margin_x, 28)
            c.drawString(
                margin_x,
                16,
                "Static analysis report — derived from immutable source snapshot",
            )
            c.drawRightString(page_w - margin_x, 16, f"Page {page_count}")
            c.restoreState()

        def new_page(size: tuple[float, float] = A4, is_cover: bool = False) -> None:
            nonlocal y, page_count, page_w, page_h
            checkpoint()
            draw_chrome(is_cover=page_count == 1)
            c.showPage()
            page_count += 1
            if page_count > self.limits.max_pdf_pages:
                raise ReportContractError("report_limit_exceeded")
            c.setPageSize(size)
            page_w, page_h = size
            y = page_h - top_margin

        def content_width() -> float:
            return float(page_w - 2 * margin_x)

        def draw_para(
            value: object, p_style: ParagraphStyle = body_style, gap: float = 4.0
        ) -> None:
            nonlocal y
            checkpoint()
            w = content_width()
            pending = [Paragraph(text(value), p_style)]
            while pending:
                checkpoint()
                p = pending.pop(0)
                _, h = p.wrap(w, page_h - top_margin - bottom_margin)
                if h > y - bottom_margin:
                    parts = p.split(w, max(0.0, y - bottom_margin))
                    if not parts:
                        new_page()
                        pending.insert(0, p)
                        continue
                    first, *rest = parts
                    _, used = first.wrap(w, y - bottom_margin)
                    first.drawOn(c, margin_x, y - used)
                    new_page()
                    pending = rest + pending
                else:
                    p.drawOn(c, margin_x, y - h)
                    y -= h + gap

        def draw_section_header(title: str, key: str, first: bool = False) -> None:
            nonlocal y
            if not first:
                new_page(A4)
            c.bookmarkPage(key)
            c.addOutlineEntry(title, key, level=0)
            draw_para(title, h1_style, gap=2.0)
            c.saveState()
            c.setStrokeColor(accent)
            c.setLineWidth(1.5)
            c.line(margin_x, y, page_w - margin_x, y)
            c.restoreState()
            y -= 10.0

        def draw_table(
            headers: list[str],
            rows: list[list[str]],
            col_widths: list[float],
            cell_style: ParagraphStyle = tbl_cell_style,
            repeat_header: bool = True,
        ) -> None:
            nonlocal y
            if not rows:
                return
            checkpoint()
            table_rows = [[Paragraph(text(h), tbl_hdr_style) for h in headers]]
            for row in rows:
                table_rows.append([Paragraph(text(cell), cell_style) for cell in row])
            t_style = TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), header_bg),
                    ("TEXTCOLOR", (0, 0), (-1, 0), navy),
                    ("GRID", (0, 0), (-1, -1), 0.4, border),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, row_alt]),
                ]
            )
            tbl = Table(
                table_rows,
                colWidths=col_widths,
                repeatRows=1 if repeat_header else 0,
                splitByRow=1,
            )
            tbl.setStyle(t_style)
            avail_h = max(0.0, y - bottom_margin)
            _, h = tbl.wrap(sum(col_widths), avail_h)
            if h <= avail_h:
                tbl.drawOn(c, margin_x, y - h)
                y -= h + 8.0
                return
            parts = tbl.split(sum(col_widths), avail_h)
            if not parts:
                new_page(A4)
                avail_h = max(0.0, y - bottom_margin)
                parts = tbl.split(sum(col_widths), avail_h) or [tbl]
            for idx, part in enumerate(parts):
                checkpoint()
                if idx > 0:
                    new_page(A4)
                _, ph = part.wrap(sum(col_widths), max(0.0, y - bottom_margin))
                part.drawOn(c, margin_x, y - ph)
                y -= ph + 8.0

        def fmt_list(items: tuple[str, ...], limit: int = 8) -> str:
            if not items:
                return "None"
            shown = list(items[:limit])
            if len(items) > limit:
                shown.append(f"+{len(items) - limit} more")
            return ", ".join(shown)

        def fmt_label(val: str) -> str:
            return val.replace("_", " ").strip().title()

        # ---------------- COVER PAGE ----------------
        c.bookmarkPage("cover")
        c.addOutlineEntry("Cover", "cover", level=0)
        c.saveState()
        c.setFillColor(navy)
        c.rect(margin_x, page_h - 140, content_width(), 90, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("DejaVuSans-Bold", 19)
        c.drawString(
            margin_x + 16, page_h - 86, "StackSense Architecture Analysis Report"
        )
        c.setFont("DejaVuSans", 10.5)
        c.setFillColor(colors.HexColor("#CBD5E1"))
        c.drawString(margin_x + 16, page_h - 108, repo_label)
        c.restoreState()
        y = page_h - 160

        cv = next(s for s in spec.sections if isinstance(s, CoverageSection))
        ov = next(s for s in spec.sections if isinstance(s, OverviewSection))
        sa = next(s for s in spec.sections if isinstance(s, SystemArchitectureSection))
        ca = next(
            s for s in spec.sections if isinstance(s, ComponentArchitectureSection)
        )
        df = next(s for s in spec.sections if isinstance(s, DependenciesFlowsSection))
        dg = next(s for s in spec.sections if isinstance(s, DiagramsSection))
        ds = next(s for s in spec.sections if isinstance(s, DiagnosticsSection))
        pr = next(s for s in spec.sections if isinstance(s, ProvenanceSection))

        cover_rows: list[list[str]] = []
        if has_display_names:
            cover_rows.append(["Project / Repository", repo_label])
        if spec.metadata.revision_sha:
            cover_rows.append(["Revision", spec.metadata.revision_sha])
        cover_rows.extend(
            [
                [
                    "Architecture Version",
                    str(spec.metadata.scope.architecture_version_id),
                ],
                [
                    "Captured At",
                    spec.metadata.captured_at.strftime("%Y-%m-%d %H:%M UTC"),
                ],
                ["Analysis Status", fmt_label(cv.coverage.analysis_status)],
                [
                    "Report Template",
                    f"{spec.metadata.template} (schema {spec.metadata.schema_version})",
                ],
            ]
        )
        draw_table(
            ["Attribute", "Value"],
            cover_rows,
            [150, content_width() - 150],
        )

        # Static-analysis disclaimer box
        c.saveState()
        c.setFillColor(card_bg)
        c.setStrokeColor(border)
        box_h = 46
        c.rect(margin_x, y - box_h, content_width(), box_h, fill=1, stroke=1)
        c.restoreState()
        disc = Paragraph(
            text(
                "Scope & Verification Notice: This report is deterministically derived "
                "from the immutable source snapshot, canonical Architecture Model, "
                "and four accepted architecture diagrams. It represents static "
                "source-code analysis and does not constitute runtime verification "
                "or a security audit."
            ),
            muted_style,
        )
        _, dh = disc.wrap(content_width() - 16, box_h)
        disc.drawOn(c, margin_x + 8, y - 8 - dh)
        y -= box_h + 14

        draw_para("Report Contents", h2_style)
        draw_table(
            ["Section", "Title", "Focus"],
            [
                [
                    "1",
                    "Architecture at a Glance",
                    "Applications, infrastructure, key metrics, and top connections",
                ],
                [
                    "2",
                    "System Architecture",
                    "Application boundaries, exposed endpoints, and dependencies",
                ],
                [
                    "3",
                    "Component Architecture",
                    "Owned services, controllers, workers, repositories, and modules",
                ],
                [
                    "4",
                    "Dependencies and Data Flows",
                    "Service interactions, messaging, and persistence flows",
                ],
                [
                    "5",
                    "Architecture Diagrams",
                    "Four accepted architecture diagrams (A4 & occupancy-aware atlas)",
                ],
                [
                    "6",
                    "Analysis Diagnostics",
                    "Authoritative analysis warnings, errors, and notices",
                ],
                [
                    "7",
                    "Coverage and Limitations",
                    "File coverage, selection bounds, and static analysis limits",
                ],
                [
                    "8",
                    "Technical Appendix",
                    "Cryptographic digests, receipts, and sampled references",
                ],
            ],
            [45, 175, content_width() - 220],
        )

        # ---------------- SECTION 1: ARCHITECTURE AT A GLANCE ----------------
        draw_section_header("1. Architecture at a Glance", "overview")
        persisted = cv.coverage.persisted_coverage
        if persisted is not None:
            total_cov_files = (
                persisted.analyzed_files_count
                + persisted.unsupported_files_count
                + persisted.failed_files_count
            )
            ratio = persisted.analyzed_files_count / max(1, total_cov_files)
            cov_pct = f"{ratio * 100:.1f}%"
        else:
            cov_pct = "Unknown"
        draw_table(
            ["Metric", "Count", "Metric", "Count"],
            [
                [
                    "Applications",
                    str(len(ov.applications)),
                    "Canonical Entities",
                    str(ov.total_entities),
                ],
                [
                    "Infrastructure & External",
                    str(len(ov.infrastructure)),
                    "Canonical Relationships",
                    str(ov.total_relationships),
                ],
                [
                    "Unresolved Findings",
                    str(ov.total_unresolved),
                    "Conflicts",
                    str(ov.total_conflicts),
                ],
                ["File Coverage", cov_pct, "Diagnostics", str(len(ds.diagnostics))],
            ],
            [135, 120, 145, content_width() - 400],
        )

        if ov.applications:
            draw_para("Applications & Entrypoints", h2_style)
            draw_table(
                ["Application", "Kind", "Components", "Source Path", "Status"],
                [
                    [
                        a.name,
                        fmt_label(a.kind),
                        str(a.component_count),
                        a.source_path or "-",
                        fmt_label(a.status),
                    ]
                    for a in ov.applications
                ],
                [130, 90, 72, content_width() - 362, 70],
            )
        else:
            draw_para(
                "No top-level application boundaries were recorded in this snapshot.",
                muted_style,
            )

        if ov.infrastructure:
            draw_para("Infrastructure & External Systems", h2_style)
            draw_table(
                ["System", "Kind", "Connected Apps", "Status"],
                [
                    [
                        inf.name,
                        fmt_label(inf.kind),
                        fmt_list(inf.connected_apps, 6),
                        fmt_label(inf.status),
                    ]
                    for inf in ov.infrastructure
                ],
                [160, 100, content_width() - 330, 70],
            )

        if ov.key_interactions:
            draw_para("Key Cross-Boundary Relationships", h2_style)
            draw_table(
                ["Source", "Relationship", "Target", "Evidence Refs", "Status"],
                [
                    [
                        r.source_name,
                        fmt_label(r.relationship_kind),
                        r.target_name,
                        fmt_ev(r),
                        fmt_label(r.status),
                    ]
                    for r in ov.key_interactions
                ],
                [130, 92, 130, 68, content_width() - 420],
            )

        # ---------------- SECTION 2: SYSTEM ARCHITECTURE ----------------
        draw_section_header("2. System Architecture", "system")
        if sa.applications:
            for app_prof in sa.applications:
                draw_para(f"{app_prof.name} ({fmt_label(app_prof.kind)})", h2_style)
                inbound_str = (
                    ", ".join(
                        f"{r.source_name} ({fmt_label(r.relationship_kind)})"
                        for r in app_prof.inbound_interactions[:8]
                    )
                    or "None recorded"
                )
                outbound_str = (
                    ", ".join(
                        f"{r.target_name} ({fmt_label(r.relationship_kind)})"
                        for r in app_prof.outbound_interactions[:8]
                    )
                    or "None recorded"
                )
                draw_table(
                    ["Property", "Details"],
                    [
                        ["Framework", app_prof.framework or "-"],
                        ["Source Path", app_prof.source_path or "-"],
                        ["Status", fmt_label(app_prof.status)],
                        ["Inbound Interactions", inbound_str],
                        ["Outbound Interactions", outbound_str],
                        [
                            "Persistence Dependencies",
                            fmt_list(app_prof.persistence_dependencies, 10),
                        ],
                        [
                            "Messaging Dependencies",
                            fmt_list(app_prof.messaging_dependencies, 10),
                        ],
                        [
                            "External Integrations",
                            fmt_list(app_prof.external_integrations, 10),
                        ],
                    ],
                    [145, content_width() - 145],
                )
        else:
            draw_para("No application boundary profiles available.", muted_style)

        if sa.cross_app_interactions:
            draw_para("Cross-Application Communication", h2_style)
            draw_table(
                ["Source", "Relationship", "Target", "Evidence Refs", "Status"],
                [
                    [
                        r.source_name,
                        fmt_label(r.relationship_kind),
                        r.target_name,
                        fmt_ev(r),
                        fmt_label(r.status),
                    ]
                    for r in sa.cross_app_interactions
                ],
                [130, 92, 130, 68, content_width() - 420],
            )

        # ---------------- SECTION 3: COMPONENT ARCHITECTURE ----------------
        draw_section_header("3. Component Architecture", "components")
        total_selected_comp = sum(g.selected_count for g in ca.application_groups)
        total_omitted_comp = sum(g.omitted_count for g in ca.application_groups)
        draw_para(
            f"Showing {total_selected_comp} high-signal architectural components "
            f"({total_omitted_comp} lower-level components summarized by category; "
            f"{ca.shared_or_unowned_count} shared/unowned).",
            muted_style,
        )
        for group in ca.application_groups:
            total_comp = group.selected_count + group.omitted_count
            draw_para(
                f"{group.application_name} ({total_comp} components)",
                h2_style,
            )
            if group.counts_by_kind:
                kind_str = " | ".join(
                    f"{fmt_label(nc.name)}: {nc.count}" for nc in group.counts_by_kind
                )
                draw_para(f"Composition: {kind_str}", muted_style)
            if group.curated_components:
                draw_table(
                    ["Component", "Kind", "Source Path", "Evidence Refs", "Status"],
                    [
                        [
                            comp.name,
                            fmt_label(comp.kind),
                            comp.source_path or "-",
                            fmt_ev(comp),
                            fmt_label(comp.status),
                        ]
                        for comp in group.curated_components
                    ],
                    [135, 76, content_width() - 344, 68, 65],
                )

        # ---------------- SECTION 4: DEPENDENCIES AND DATA FLOWS ----------------
        draw_section_header("4. Dependencies and Data Flows", "flows")
        draw_para(df.static_disclaimer, muted_style)
        svc_rows = [
            r
            for r in df.rows
            if r.category in {"service_call", "messaging", "general", "api_routing"}
        ]
        data_rows = [
            r
            for r in df.rows
            if r.category in {"persistence", "data_store", "database"}
        ]
        ext_rows = [
            r for r in df.rows if r.category in {"external", "external_integration"}
        ]
        other_rows = [
            r
            for r in df.rows
            if r not in svc_rows and r not in data_rows and r not in ext_rows
        ]
        if svc_rows or other_rows:
            draw_para("Service Interactions & Messaging", h2_style)
            draw_table(
                ["Source", "Interaction", "Target", "Evidence Refs", "Status"],
                [
                    [
                        r.source_name,
                        fmt_label(r.relationship_kind),
                        r.target_name,
                        fmt_ev(r),
                        fmt_label(r.status),
                    ]
                    for r in [*svc_rows, *other_rows]
                ],
                [135, 91, 135, 68, content_width() - 429],
            )
        if data_rows:
            draw_para("Data Persistence & Store Flows", h2_style)
            draw_table(
                ["Source", "Flow", "Data Store", "Evidence Refs", "Status"],
                [
                    [
                        r.source_name,
                        fmt_label(r.relationship_kind),
                        r.target_name,
                        fmt_ev(r),
                        fmt_label(r.status),
                    ]
                    for r in data_rows
                ],
                [135, 91, 135, 68, content_width() - 429],
            )
        if ext_rows:
            draw_para("External Integrations", h2_style)
            draw_table(
                ["Source", "Integration", "External Target", "Evidence Refs", "Status"],
                [
                    [
                        r.source_name,
                        fmt_label(r.relationship_kind),
                        r.target_name,
                        fmt_ev(r),
                        fmt_label(r.status),
                    ]
                    for r in ext_rows
                ],
                [135, 91, 135, 68, content_width() - 429],
            )
        if not df.rows:
            draw_para(
                "No non-containment dependency or data-flow relationships recorded.",
                muted_style,
            )

        # ---------------- SECTION 5: ARCHITECTURE DIAGRAMS ----------------
        inputs = {d.template: d for d in spec.diagram_inputs}
        pages = sorted({p.page_index for p in dg.placements})
        tiles_by_template: dict[Any, list[Any]] = {}
        for p in dg.placements:
            if p.slot_id == "tile":
                tiles_by_template.setdefault(p.template, []).append(p)

        kind_by_id_by_template: dict[Any, dict[str, str]] = {}
        for tpl_key, d_inp in inputs.items():
            kmap: dict[str, str] = {}
            for node in d_inp.prepared_diagram.spec.nodes:
                kval = getattr(node, "kind", None)
                kmap[str(node.id)] = str(getattr(kval, "value", kval) or "unknown")
            for grp in getattr(d_inp.prepared_diagram.spec, "groups", ()) or ():
                kval = getattr(grp, "kind", None)
                kmap[str(grp.id)] = str(
                    getattr(kval, "value", kval) or "canonical_container"
                )
            kind_by_id_by_template[tpl_key] = kmap

        legend_items = (
            ("Frontend", (0.86, 0.93, 0.99), (0.15, 0.39, 0.72)),
            ("Backend", (0.90, 0.91, 0.99), (0.24, 0.28, 0.68)),
            ("Ctrl/API", (0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            ("Service/Worker", (0.86, 0.96, 0.91), (0.09, 0.47, 0.30)),
            ("Component/Repo", (0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            ("Database", (0.99, 0.95, 0.84), (0.65, 0.41, 0.05)),
            ("Queue/Broker", (0.99, 0.91, 0.85), (0.72, 0.32, 0.06)),
            ("External", (0.96, 0.90, 0.98), (0.50, 0.19, 0.58)),
        )

        def page_dims_for(slot_page_size: str) -> tuple[float, float]:
            if slot_page_size == "A4_LANDSCAPE":
                dims = landscape(A4)
                return (float(dims[0]), float(dims[1]))
            return (float(A4[0]), float(A4[1]))

        for index in pages:
            placements = [p for p in dg.placements if p.page_index == index]
            size = page_dims_for(placements[0].page_size)
            new_page(size)
            if index == pages[0]:
                c.bookmarkPage("diagrams")
                c.addOutlineEntry("5. Architecture Diagrams", "diagrams", level=0)
            c.saveState()
            c.setFont("DejaVuSans-Bold", 11.5)
            c.setFillColor(navy)
            c.drawString(36, size[1] - 44, "5. Architecture Diagrams")
            # Draw compact semantic color legend in top-right band
            lx = size[0] - 36
            legend_y = size[1] - 46 if size[0] >= 700 else size[1] - 58
            c.setFont("DejaVuSans", 6.5)
            for lbl, fill_rgb, stroke_rgb in reversed(legend_items):
                tw = c.stringWidth(lbl, "DejaVuSans", 6.5)
                lx -= tw + 14
                c.setFillColorRGB(*fill_rgb)
                c.setStrokeColorRGB(*stroke_rgb)
                c.setLineWidth(0.6)
                c.rect(lx, legend_y, 7, 7, fill=1, stroke=1)
                c.setFillColor(slate)
                c.drawString(lx + 9, legend_y + 1, lbl)
            c.restoreState()

            for p in placements:
                checkpoint()
                d = inputs[p.template]
                x0, y0, x1, y1 = (v / 1000 for v in p.clip_rect)
                tpl_tiles = tiles_by_template.get(p.template, [])
                if p.slot_id == "overview_page":
                    subtitle = f"Overview Key Map ({len(tpl_tiles)} A4 Atlas Tiles)"
                elif p.slot_id == "tile" and tpl_tiles:
                    t_num = next(
                        (
                            idx + 1
                            for idx, tp in enumerate(tpl_tiles)
                            if tp.page_index == p.page_index
                        ),
                        (p.tile_row or 0) + 1,
                    )
                    subtitle = f"Atlas Tile T{t_num} of {len(tpl_tiles)} (A4 Landscape)"
                else:
                    subtitle = f"Full View ({p.page_size.replace('_', ' ')})"

                c.saveState()
                c.setFont("DejaVuSans-Bold", 9.5)
                c.setFillColor(navy)
                c.drawString(x0, y1 + 8, f"{p.caption} - {subtitle}")
                c.setStrokeColor(border)
                c.setLineWidth(0.75)
                c.rect(x0, y0, x1 - x0, y1 - y0, stroke=1, fill=0)
                c.restoreState()

                c.saveState()
                clip = c.beginPath()
                clip.rect(x0, y0, x1 - x0, y1 - y0)
                c.clipPath(clip, stroke=0)
                scale = p.scale_numerator / p.scale_denominator / 1000
                tx = p.translation_mpt_x / 1000
                ty = y1 + (p.translation_mpt_y - p.clip_rect[1]) / 1000
                c.transform(scale, 0, 0, -scale, tx, ty)
                c.addLiteral(f"/SS_{d.template.value} BMC")
                self._draw_vectors(
                    c,
                    d.prepared_diagram.layout,
                    checkpoint,
                    kind_by_id=kind_by_id_by_template.get(p.template),
                )
                c.addLiteral("EMC")
                c.restoreState()

                # Outside BMC/EMC: draw 1-to-1 overview boxes or continuation badges
                if p.slot_id == "overview_page" and tpl_tiles:
                    c.saveState()
                    c.setStrokeColor(colors.HexColor("#1D4ED8"))
                    c.setFillColor(colors.HexColor("#1D4ED8"))
                    c.setLineWidth(0.75)
                    c.setDash(3, 2)
                    c.setFont("DejaVuSans-Bold", 7)
                    for tidx, tp in enumerate(tpl_tiles):
                        if tp.tile_world_rect is None:
                            continue
                        wx0, wy0, wx1, wy1 = tp.tile_world_rect
                        rx0 = max(x0, min(x1, wx0 * scale + tx))
                        rx1 = max(x0, min(x1, wx1 * scale + tx))
                        ry_top = max(y0, min(y1, -wy0 * scale + ty))
                        ry_bot = max(y0, min(y1, -wy1 * scale + ty))
                        if rx1 > rx0 and ry_top > ry_bot:
                            c.rect(
                                rx0,
                                ry_bot,
                                rx1 - rx0,
                                ry_top - ry_bot,
                                stroke=1,
                                fill=0,
                            )
                            c.drawString(rx0 + 3, ry_top - 9, f"T{tidx + 1}")
                    c.restoreState()
                elif (
                    p.slot_id == "tile"
                    and p.tile_world_rect is not None
                    and len(tpl_tiles) > 1
                ):
                    wx0, wy0, wx1, wy1 = p.tile_world_rect
                    self_idx = next(
                        (
                            idx
                            for idx, tp in enumerate(tpl_tiles)
                            if tp.page_index == p.page_index
                        ),
                        0,
                    )
                    # Find cross-tile route continuations
                    continuations: list[tuple[float, float, str]] = []
                    seen_cont: set[tuple[int, str]] = set()
                    for route in d.prepared_diagram.layout.routes:
                        for sec in route.sections:
                            sx, sy = sec.start.x, sec.start.y
                            ex, ey = sec.end.x, sec.end.y
                            s_in = wx0 <= sx <= wx1 and wy0 <= sy <= wy1
                            e_in = wx0 <= ex <= wx1 and wy0 <= ey <= wy1
                            if s_in == e_in:
                                continue
                            out_pt = (ex, ey) if s_in else (sx, sy)
                            in_pt = (sx, sy) if s_in else (ex, ey)
                            target_idx = next(
                                (
                                    idx
                                    for idx, tp in enumerate(tpl_tiles)
                                    if idx != self_idx
                                    and tp.tile_world_rect is not None
                                    and tp.tile_world_rect[0]
                                    <= out_pt[0]
                                    <= tp.tile_world_rect[2]
                                    and tp.tile_world_rect[1]
                                    <= out_pt[1]
                                    <= tp.tile_world_rect[3]
                                ),
                                None,
                            )
                            if target_idx is None:
                                continue
                            label_txt = (
                                f"-> T{target_idx + 1}"
                                if s_in
                                else f"<- T{target_idx + 1}"
                            )
                            key_c = (target_idx, label_txt)
                            if key_c in seen_cont:
                                continue
                            seen_cont.add(key_c)
                            # Clamp indicator position onto clip boundary
                            px = max(x0 + 18, min(x1 - 24, in_pt[0] * scale + tx))
                            py = max(y0 + 6, min(y1 - 10, -in_pt[1] * scale + ty))
                            continuations.append((px, py, label_txt))
                    if continuations:
                        c.saveState()
                        c.setFont("DejaVuSans-Bold", 6.5)
                        for px, py, lbl_txt in continuations[:12]:
                            c.setFillColor(colors.HexColor("#EFF6FF"))
                            c.setStrokeColor(accent)
                            c.setLineWidth(0.5)
                            bw = c.stringWidth(lbl_txt, "DejaVuSans-Bold", 6.5) + 6
                            c.rect(px - 3, py - 2, bw, 9, fill=1, stroke=1)
                            c.setFillColor(accent)
                            c.drawString(px, py, lbl_txt)
                        c.restoreState()

                node_n = len(d.prepared_diagram.layout.nodes)
                edge_n = len(d.prepared_diagram.layout.routes)
                reasons_str = (
                    ", ".join(d.coverage.reasons)
                    if d.coverage.reasons
                    else "Complete within scope"
                )
                cap = Paragraph(
                    text(
                        f"View: {d.coverage.view_state} | Nodes: {node_n} | "
                        f"Routes: {edge_n} | Coverage: {reasons_str}"
                    ),
                    muted_style,
                )
                _, ch = cap.wrap(x1 - x0, 40)
                cap.drawOn(c, x0, y0 - 4 - ch)

        # ---------------- SECTION 6: ANALYSIS DIAGNOSTICS ----------------
        draw_section_header("6. Analysis Diagnostics", "diagnostics")
        if not ds.diagnostics:
            draw_para(ds.empty_disclaimer, body_style)
        else:
            sev_counts = Counter(diag.severity.lower() for diag in ds.diagnostics)
            draw_table(
                ["Severity", "Count"],
                [[sev.upper(), str(cnt)] for sev, cnt in sorted(sev_counts.items())],
                [140, content_width() - 140],
            )
            diag_rows = []
            for diag in ds.diagnostics:
                msg = (
                    diag.message
                    if diag.withheld_reason is None
                    else f"Message withheld: {diag.withheld_reason}"
                )
                loc = diag.source_ref.path or "-"
                if diag.source_ref.line is not None:
                    loc += f":{diag.source_ref.line}"
                diag_rows.append(
                    [
                        diag.severity.upper(),
                        f"{diag.code} ({diag.stage})",
                        msg,
                        loc,
                    ]
                )
            draw_table(
                ["Severity", "Code / Stage", "Message", "Source Location"],
                diag_rows,
                [60, 125, content_width() - 310, 125],
            )

        # ---------------- SECTION 7: COVERAGE AND LIMITATIONS ----------------
        draw_section_header("7. Coverage and Limitations", "coverage")
        if persisted is not None:
            draw_table(
                ["File Coverage Metric", "Count"],
                [
                    ["Analyzed Files", str(persisted.analyzed_files_count)],
                    ["Unsupported Files", str(persisted.unsupported_files_count)],
                    ["Failed Files", str(persisted.failed_files_count)],
                    ["Excluded Files", str(persisted.excluded_files_count)],
                    ["Partial Coverage", "Yes" if persisted.is_partial else "No"],
                ],
                [180, content_width() - 180],
            )
        draw_table(
            ["Report Selection Scope", "Selected", "Omitted"],
            [
                [
                    "Canonical Inventory",
                    str(cv.coverage.selected_inventory_count),
                    str(cv.coverage.omitted_inventory_count),
                ],
                [
                    "Diagnostics",
                    str(cv.coverage.selected_diagnostic_count),
                    str(cv.coverage.omitted_diagnostic_count),
                ],
                [
                    "Source References (Appendix)",
                    str(cv.coverage.selected_reference_count),
                    str(cv.coverage.omitted_reference_count),
                ],
            ],
            [200, 100, content_width() - 300],
        )
        draw_para("Diagram Coverage", h2_style)
        draw_table(
            ["Diagram", "View State", "Partial", "Bounded", "Notes"],
            [
                [
                    fmt_label(d.template.value),
                    fmt_label(d.coverage.view_state),
                    "Yes" if d.coverage.source_partial else "No",
                    "Yes" if d.coverage.selection_bounded else "No",
                    ", ".join(d.coverage.reasons) if d.coverage.reasons else "None",
                ]
                for d in spec.diagram_inputs
            ],
            [125, 80, 50, 55, content_width() - 310],
        )
        if cv.coverage.limitation_codes:
            draw_para(
                "Recorded limitation codes: " + ", ".join(cv.coverage.limitation_codes),
                muted_style,
            )
        draw_para(
            "Interpretation Notice: UNKNOWN and unavailable values do not indicate "
            "zero or completeness. Findings preserve canonical uncertainty and "
            "conflict; static source references do not establish runtime behavior. "
            "Unsupported glyphs are escaped as [U+XXXX].",
            muted_style,
        )

        # ---------------- SECTION 8: TECHNICAL APPENDIX ----------------
        draw_section_header("8. Technical Appendix", "provenance")
        draw_table(
            ["Provenance Field", "Digest / Value"],
            [
                ["Report ID", str(spec.metadata.report_id)],
                ["Report Spec Digest", spec.report_spec_digest],
                ["Source Snapshot Digest", pr.source_snapshot_digest],
                ["Selection Policy", pr.selection_policy],
                ["Font Licenses", ", ".join(pr.font_licenses)],
                [
                    "Font License Notice SHA-256",
                    hashlib.sha256(pr.font_license_notice.encode("utf-8")).hexdigest(),
                ],
            ],
            [155, content_width() - 155],
            cell_style=mono_cell_style,
        )

        draw_para("Accepted Diagram Receipts", h2_style)
        receipt_rows = []
        for receipt in pr.diagram_receipts:
            dref = receipt.accepted.reference
            receipt_rows.append(
                [
                    fmt_label(str(dref.binding.slot.template)),
                    str(dref.generation_id),
                    str(dref.artifact_id),
                    dref.input_fingerprint[:24] + "...",
                    f"{dref.size_bytes:,} B",
                ]
            )
        draw_table(
            ["Template", "Generation ID", "Artifact ID", "Fingerprint", "Size"],
            receipt_rows,
            [95, 130, 130, 100, content_width() - 455],
            cell_style=mono_cell_style,
        )

        if pr.diagnostic_ids:
            draw_para("Diagnostic IDs", h2_style)
            draw_para(
                ", ".join(
                    f"{sev.upper()} {code}: {diag_id}"
                    for diag_id, code, sev in pr.diagnostic_ids
                ),
                mono_cell_style,
            )

        if not spec.metadata.display_names_available or not spec.metadata.revision_sha:
            draw_para(
                "Capture Metadata Note: Project/repository display names or revision "
                "identifier were not included in the available capture metadata.",
                muted_style,
            )

        if pr.source_refs:
            with_loc = [r for r in pr.source_refs if getattr(r, "path", None)]
            if with_loc:
                draw_para(
                    "Source Evidence References "
                    f"(repository-relative, {len(with_loc)} shown)",
                    h2_style,
                )
                ev_rows = []
                for sref in with_loc:
                    data = sref.model_dump(mode="python", exclude_none=True)
                    loc = str(data["path"])
                    if data.get("line") is not None:
                        loc += f":{data['line']}"
                    strength_pol = (
                        f"{data.get('strength', '-')} / {data.get('polarity', '-')}"
                    )
                    ev_rows.append(
                        [
                            str(data.get("source_record_type", "evidence")),
                            strength_pol,
                            loc,
                        ]
                    )
                draw_table(
                    ["Type", "Strength / Polarity", "Location"],
                    ev_rows,
                    [75, 135, content_width() - 210],
                    cell_style=mono_cell_style,
                )
            else:
                draw_para(
                    f"Canonical Record References ({len(pr.source_refs)} shown)",
                    h2_style,
                )
                canon_rows = []
                for sref in pr.source_refs:
                    data = sref.model_dump(mode="python", exclude_none=True)
                    canon_rows.append(
                        [
                            str(data.get("source_record_type", "record")),
                            str(data.get("logical_id", "-")),
                        ]
                    )
                draw_table(
                    ["Record Type", "Canonical ID"],
                    canon_rows,
                    [110, content_width() - 110],
                    cell_style=mono_cell_style,
                )
                draw_para(
                    "Note: Direct source coordinates were not recorded for these "
                    "canonical references.",
                    muted_style,
                )

        draw_chrome(is_cover=page_count == 1)

    @staticmethod
    def _draw_vectors(
        c: Any,
        layout: Any,
        checkpoint: Any,
        kind_by_id: dict[str, str] | None = None,
    ) -> None:
        # Semantic category palette matching Section 5 legend
        palette: dict[
            str, tuple[tuple[float, float, float], tuple[float, float, float]]
        ] = {
            "frontend_app": ((0.86, 0.93, 0.99), (0.15, 0.39, 0.72)),
            "frontend": ((0.86, 0.93, 0.99), (0.15, 0.39, 0.72)),
            "application": ((0.90, 0.91, 0.99), (0.24, 0.28, 0.68)),
            "backend": ((0.90, 0.91, 0.99), (0.24, 0.28, 0.68)),
            "service": ((0.86, 0.96, 0.91), (0.09, 0.47, 0.30)),
            "services": ((0.86, 0.96, 0.91), (0.09, 0.47, 0.30)),
            "worker": ((0.86, 0.96, 0.91), (0.09, 0.47, 0.30)),
            "workers": ((0.86, 0.96, 0.91), (0.09, 0.47, 0.30)),
            "controller": ((0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            "controllers": ((0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            "api_endpoint": ((0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            "endpoint": ((0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            "endpoints": ((0.85, 0.96, 0.98), (0.05, 0.45, 0.56)),
            "component": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "components": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "module": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "modules": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "repository": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "repositories": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "data_repository": ((0.93, 0.91, 0.98), (0.36, 0.25, 0.62)),
            "database": ((0.99, 0.95, 0.84), (0.65, 0.41, 0.05)),
            "cache": ((0.99, 0.95, 0.84), (0.65, 0.41, 0.05)),
            "object_storage": ((0.99, 0.95, 0.84), (0.65, 0.41, 0.05)),
            "queue": ((0.99, 0.91, 0.85), (0.72, 0.32, 0.06)),
            "external_service": ((0.96, 0.90, 0.98), (0.50, 0.19, 0.58)),
            "library": ((0.94, 0.95, 0.97), (0.35, 0.40, 0.46)),
            "canonical_container": ((0.95, 0.97, 0.99), (0.22, 0.36, 0.52)),
            "synthetic_group": ((0.95, 0.96, 0.98), (0.38, 0.45, 0.53)),
        }
        default_colors = ((0.93, 0.94, 0.96), (0.35, 0.40, 0.46))

        def colors_for(
            item_id: str, is_group: bool
        ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
            raw_kind = (kind_by_id or {}).get(item_id, "")
            key = raw_kind.lower()
            fill_rgb, stroke_rgb = palette.get(key, default_colors)
            if is_group:
                # Lighter tint for compound containers so nested nodes stay crisp
                r, g, b = fill_rgb
                fill_rgb = (
                    min(1.0, r + (1.0 - r) * 0.45),
                    min(1.0, g + (1.0 - g) * 0.45),
                    min(1.0, b + (1.0 - b) * 0.45),
                )
            return fill_rgb, stroke_rgb

        c.setLineWidth(1400)
        for item in layout.groups:
            checkpoint()
            b = item.box
            fill_rgb, stroke_rgb = colors_for(str(item.id), is_group=True)
            c.setFillColorRGB(*fill_rgb)
            c.setStrokeColorRGB(*stroke_rgb)
            c.rect(b.x, b.y, b.width, b.height, stroke=1, fill=1)

        c.setLineWidth(1000)
        for item in layout.nodes:
            checkpoint()
            b = item.box
            fill_rgb, stroke_rgb = colors_for(str(item.id), is_group=False)
            c.setFillColorRGB(*fill_rgb)
            c.setStrokeColorRGB(*stroke_rgb)
            c.rect(b.x, b.y, b.width, b.height, stroke=1, fill=1)
        c.setStrokeColorRGB(0.1, 0.4, 0.65)
        for route in layout.routes:
            checkpoint()
            for s in route.sections:
                points = (s.start, *s.bends, s.end)
                path = c.beginPath()
                path.moveTo(points[0].x, points[0].y)
                for p in points[1:]:
                    path.lineTo(p.x, p.y)
                c.drawPath(path, stroke=1, fill=0)
                p, q = points[-2:]
                dx, dy = q.x - p.x, q.y - p.y
                scale = max(abs(dx), abs(dy), 1)
                ux, uy = dx * 6000 // scale, dy * 6000 // scale
                path = c.beginPath()
                path.moveTo(q.x - ux - uy // 2, q.y - uy + ux // 2)
                path.lineTo(q.x, q.y)
                path.lineTo(q.x - ux + uy // 2, q.y - uy - ux // 2)
                c.drawPath(path, stroke=1, fill=0)
        glyphs = {g.id: g for g in layout.glyphs}
        c.setFillColorRGB(0.05, 0.08, 0.12)
        for label in layout.labels:
            checkpoint()
            for place in label.glyphs:
                c.saveState()
                c.translate(place.origin.x, place.origin.y)
                path = c.beginPath()
                current = (0.0, 0.0)
                for command in glyphs[place.glyph_id].commands:
                    o = command.operands
                    if command.command == "M":
                        path.moveTo(*o)
                        current = (float(o[0]), float(o[1]))
                    elif command.command == "L":
                        path.lineTo(*o)
                        current = (float(o[0]), float(o[1]))
                    elif command.command == "C":
                        path.curveTo(*o)
                        current = (float(o[-2]), float(o[-1]))
                    elif command.command == "Q":
                        x, y = current
                        cx, cy, ex, ey = o
                        path.curveTo(
                            x + 2 * (cx - x) / 3,
                            y + 2 * (cy - y) / 3,
                            ex + 2 * (cx - ex) / 3,
                            ey + 2 * (cy - ey) / 3,
                            ex,
                            ey,
                        )
                        current = (float(ex), float(ey))
                    else:
                        path.close()
                c.drawPath(path, stroke=0, fill=1)
                c.restoreState()

    def _validate_rendered_pdf(self, pdf_bytes: bytes, spec: ReportSpec) -> int:
        if len(pdf_bytes) > self.limits.max_pdf_bytes:
            raise ReportContractError("report_limit_exceeded")
        if not pdf_bytes.startswith(b"%PDF-") or b"%%EOF" not in pdf_bytes[-1024:]:
            raise ReportContractError("report_integrity_error")
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=True)
        if (
            reader.is_encrypted
            or not 1 <= len(reader.pages) <= self.limits.max_pdf_pages
        ):
            raise ReportContractError("report_integrity_error")
        forbidden = {
            "/JavaScript",
            "/JS",
            "/OpenAction",
            "/AA",
            "/EmbeddedFiles",
            "/Filespec",
            "/URI",
            "/Launch",
            "/GoToR",
            "/RichMedia",
            "/XFA",
        }
        seen: set[tuple[int, int]] = set()
        visited = stream_bytes = 0

        def visit(value: Any) -> None:
            nonlocal visited, stream_bytes
            visited += 1
            if visited > 200000:
                raise ReportContractError("report_limit_exceeded")
            if isinstance(value, IndirectObject):
                key = (value.idnum, value.generation)
                if key in seen:
                    return
                seen.add(key)
                visit(value.get_object())
                return
            if isinstance(value, dict):
                if (
                    forbidden.intersection(str(k) for k in value)
                    or str(value.get("/S")) in forbidden
                ):
                    raise ReportContractError("report_integrity_error")
                if isinstance(value, StreamObject):
                    stream_bytes += len(value.get_data())
                    if stream_bytes > self.limits.max_staged_bytes:
                        raise ReportContractError("report_limit_exceeded")
                for child in value.values():
                    visit(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    visit(child)

        visit(reader.trailer)
        if (
            reader.metadata is None
            or reader.metadata.get("/Subject") != "C4:" + spec.report_spec_digest
        ):
            raise ReportContractError("report_integrity_error")
        a4_dims = tuple(sorted(round(v) for v in A4))
        allowed_sizes = (
            {a4_dims}
            if spec.metadata.template == TEMPLATE_NAME_V2
            else {a4_dims, tuple(sorted(round(v) for v in A3))}
        )
        for page in reader.pages:
            dims = tuple(
                sorted(
                    (
                        round(float(page.mediabox.width)),
                        round(float(page.mediabox.height)),
                    )
                )
            )
            if dims not in allowed_sizes:
                raise ReportContractError("report_integrity_error")
        expected = {
            "/SS_" + d.template.value: d.prepared_diagram.layout
            for d in spec.diagram_inputs
        }
        observed: Counter[str] = Counter()
        section = next(s for s in spec.sections if isinstance(s, DiagramsSection))
        wanted = Counter("/SS_" + p.template.value for p in section.placements)
        for page in reader.pages:
            current: str | None = None
            operators: Counter[bytes] = Counter()
            rectangles: list[tuple[int, ...]] = []
            for operands, operator in ContentStream(
                page.get_contents(), reader
            ).operations:
                if operator == b"BMC":
                    current = str(operands[0])
                    operators = Counter()
                    rectangles = []
                elif operator == b"EMC" and current is not None:
                    if current not in expected:
                        raise ReportContractError("report_integrity_error")
                    layout = expected[current]
                    boxes = [
                        (n.box.x, n.box.y, n.box.width, n.box.height)
                        for n in (*layout.groups, *layout.nodes)
                    ]
                    if rectangles != boxes:
                        raise ReportContractError("report vector rectangle mismatch")
                    wanted_ops: Counter[bytes] = Counter()
                    for route in layout.routes:
                        for route_section in route.sections:
                            wanted_ops[b"m"] += 2
                            wanted_ops[b"l"] += len(route_section.bends) + 3
                    glyphs = {g.id: g for g in layout.glyphs}
                    for label in layout.labels:
                        for place in label.glyphs:
                            for command in glyphs[place.glyph_id].commands:
                                wanted_ops[
                                    {
                                        "M": b"m",
                                        "L": b"l",
                                        "Q": b"c",
                                        "C": b"c",
                                        "Z": b"h",
                                    }[command.command]
                                ] += 1
                    if any(operators[op] != count for op, count in wanted_ops.items()):
                        raise ReportContractError("report vector path mismatch")
                    observed[current] += 1
                    current = None
                elif current is not None:
                    operators[operator] += 1
                    if operator == b"re":
                        rectangles.append(tuple(int(v) for v in operands))
        if observed != wanted:
            raise ReportContractError("report four-diagram embedding mismatch")
        return len(reader.pages)
