"""Report preparation logic: composing public services, C2 readers,

and building C4 ReportSpec.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import UUID

from backend.platform.delivery.contracts import (
    DiagramTemplate,
    PublicationReceipt,
    WorkExecutionContext,
)
from backend.platform.diagrams.contracts import DiagramReadPort
from backend.platform.reports.configuration import ReportRuntimeConfig
from backend.platform.reports.contracts import (
    TEMPLATE_NAME,
    TEMPLATE_NAME_V2,
    AnalysisCoverage,
    ApplicationBoundaryProfile,
    ApplicationComponentGroup,
    AppOverviewItem,
    ComponentArchitectureSection,
    CoverageSection,
    CuratedComponentRow,
    DependenciesFlowsSection,
    DiagnosticsSection,
    DiagramProvenance,
    DiagramsSection,
    InfraOverviewItem,
    InventorySection,
    MetadataSection,
    NamedCount,
    OmittedTotals,
    OverviewSection,
    PreparedReport,
    ProvenanceSection,
    RelationshipSummaryRow,
    ReportContractError,
    ReportCoverage,
    ReportDiagnostic,
    ReportDiagramInput,
    ReportDiagramPlacement,
    ReportInputSnapshot,
    ReportMetadata,
    ReportSection,
    ReportSourceKind,
    ReportSourceRef,
    ReportSpec,
    SystemArchitectureSection,
)
from backend.platform.reports.model import (
    c4_canonical_bytes,
    c4_report_resource_id,
    c4_report_spec_digest,
    c4_source_snapshot_digest,
)

FONTS_DIR = Path(__file__).resolve().parent.parent / "diagrams" / "assets" / "fonts"


class ArchitectureQueryPort(Protocol):
    def get_version(self, version_id: UUID, project_id: UUID) -> Any: ...
    def list_entities(
        self, version_id: UUID, project_id: UUID, *, limit: int, offset: int
    ) -> Any: ...
    def list_relationships(
        self, version_id: UUID, project_id: UUID, *, limit: int, offset: int
    ) -> Any: ...
    def list_evidence(
        self, version_id: UUID, project_id: UUID, *, limit: int, offset: int
    ) -> Any: ...
    def list_unresolved(
        self, version_id: UUID, project_id: UUID, *, limit: int, offset: int
    ) -> Any: ...
    def list_conflicts(
        self, version_id: UUID, project_id: UUID, *, limit: int, offset: int
    ) -> Any: ...


class AnalysisLifecyclePort(Protocol):
    def get_analysis(self, analysis_id: UUID, project_id: UUID) -> Any: ...
    def list_diagnostics(
        self,
        analysis_id: UUID,
        project_id: UUID,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> Any: ...


def load_verified_font_assets() -> tuple[tuple[str, str, bytes], ...]:
    """Load font assets from verified diagrams directory."""
    assets: list[tuple[str, str, bytes]] = []
    manifest = json.loads((FONTS_DIR / "font-manifest.json").read_bytes())
    if (
        hashlib.sha256((FONTS_DIR / "LICENSE.dejavu.txt").read_bytes()).hexdigest()
        != manifest["license_sha256"]
    ):
        raise ReportContractError("report_font_integrity")
    for item in manifest["files"]:
        data = (FONTS_DIR / item["name"]).read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        if sha256 != item["sha256"] or len(data) != item["size_bytes"]:
            raise ReportContractError("report_font_integrity")
        assets.append((item["name"], sha256, data))
    return tuple(assets)


class ReportPreparer:
    """Orchestrates public source reads and diagram capture to build ReportSpec."""

    def __init__(
        self,
        architecture_query: ArchitectureQueryPort,
        analysis_lifecycle: AnalysisLifecyclePort,
        diagram_reader: DiagramReadPort,
        config: ReportRuntimeConfig | None = None,
        platform_gateway: Any = None,
    ) -> None:
        self.architecture_query = architecture_query
        self.analysis_lifecycle = analysis_lifecycle
        self.diagram_reader = diagram_reader
        self.config = config or ReportRuntimeConfig()
        self.limits = self.config.limits
        self.profile = self.config.profile
        self.platform_gateway = platform_gateway or getattr(
            analysis_lifecycle, "_source_gateway", None
        )

    def prepare(
        self,
        context: WorkExecutionContext,
    ) -> tuple[ReportSpec, ReportInputSnapshot, PreparedReport]:
        """Prepare immutable snapshot and specification from execution context."""
        context.control.checkpoint()
        work = context.attempt.work
        scope = work.scope
        barrier = context.prerequisites
        if barrier is None:
            raise ReportContractError("Report requires BarrierReceipt prerequisites")
        if barrier.scope != scope:
            raise ReportContractError("Barrier scope mismatch with work scope")

        # 1. Read all four diagrams in fixed order
        ordered_templates = (
            DiagramTemplate.OVERVIEW,
            DiagramTemplate.COMPONENT,
            DiagramTemplate.DEPENDENCY,
            DiagramTemplate.DATA_FLOW,
        )

        receipts_by_template: dict[DiagramTemplate, PublicationReceipt] = {}
        for diag_receipt in barrier.diagrams:
            tpl = diag_receipt.accepted.reference.binding.slot.template
            if isinstance(tpl, DiagramTemplate):
                receipts_by_template[tpl] = diag_receipt

        diagram_inputs: list[ReportDiagramInput] = []
        diagram_assets: list[tuple[str, str, bytes]] = []
        for tpl in ordered_templates:
            receipt = receipts_by_template.get(tpl)
            if receipt is None:
                raise ReportContractError(f"Missing required diagram template: {tpl}")
            ref = receipt.accepted.reference
            prepared_diagram = self.diagram_reader.read_exact(scope, ref)
            diag_input = ReportDiagramInput(
                receipt=receipt,
                scope=scope,
                template=tpl,
                schema_version="1.0.0",
                profile=ref.binding,
                semantic_digest=prepared_diagram.spec.semantic_digest,
                layout_digest=prepared_diagram.layout.layout_digest,
                member_digests=tuple(
                    (m.member, m.sha256)
                    for m in prepared_diagram.descriptor.manifest.members
                ),
                coverage=prepared_diagram.spec.coverage,
                provenance=DiagramProvenance(
                    diagram_id=prepared_diagram.spec.diagram_id, template=tpl
                ),
                prepared_diagram=prepared_diagram,
            )
            diagram_inputs.append(diag_input)
            spec_bytes = prepared_diagram.spec.to_bytes()
            diagram_assets.append(
                (
                    f"{tpl.value}-spec.json",
                    hashlib.sha256(spec_bytes).hexdigest(),
                    spec_bytes,
                )
            )

        context.control.checkpoint()

        # 2. Capture Authoritative Diagnostics
        all_diagnostics = self._capture_diagnostics(scope.analysis_id, scope.project_id)
        context.control.checkpoint()

        # 3. Capture Canonical Architecture
        inventory_data = self._capture_inventory(
            scope.architecture_version_id, scope.project_id
        )
        context.control.checkpoint()

        # 4. Coverage and Limitations
        coverage = ReportCoverage(
            total_entities=inventory_data["total_entities"],
            total_relationships=inventory_data["total_relationships"],
            total_evidence=inventory_data["total_evidence"],
            total_unresolved=inventory_data["total_unresolved"],
            total_conflicts=inventory_data["total_conflicts"],
            analysis_status=inventory_data["analysis_status"],
            persisted_coverage=inventory_data.get("persisted_coverage"),
            selected_inventory_count=len(inventory_data["selected_entities"]),
            omitted_inventory_count=max(
                0,
                inventory_data["total_entities"]
                - len(inventory_data["selected_entities"]),
            ),
            selected_diagnostic_count=len(all_diagnostics),
            omitted_diagnostic_count=0,
            selected_reference_count=len(inventory_data["selected_entities"])
            + len(inventory_data["selected_relationships"]),
            omitted_reference_count=max(
                0,
                (
                    inventory_data["total_entities"]
                    + inventory_data["total_relationships"]
                )
                - (
                    len(inventory_data["selected_entities"])
                    + len(inventory_data["selected_relationships"])
                ),
            ),
            diagnostic_cap_indicated=None,
            limitation_codes=("diagnostic_cap_observation_unavailable",),
        )

        # 5. Build Placements
        placements = self._compute_placements(diagram_inputs)

        # 6. Compute Metadata & Digests
        font_assets = load_verified_font_assets()
        asset_hashes = tuple(a[1] for a in font_assets)
        font_manifest_digest = hashlib.sha256(
            "".join(sorted(asset_hashes)).encode("utf-8")
        ).hexdigest()

        captured_summary = {
            "inventory": inventory_data,
            "diagnostics": [d.model_dump(mode="python") for d in all_diagnostics],
            "diagrams": [d.model_dump(mode="python") for d in diagram_inputs],
        }
        receipt_ids = tuple(d.receipt.receipt_id for d in diagram_inputs)
        source_snapshot_digest = c4_source_snapshot_digest(
            version_id=scope.architecture_version_id,
            analysis_id=scope.analysis_id,
            canonical_digest=scope.canonical_digest,
            captured_data=captured_summary,
            receipt_ids=receipt_ids,
            asset_hashes=asset_hashes,
        )

        report_id = c4_report_resource_id(
            scope=scope,
            binding=work.binding,
            input_fingerprint=work.input_fingerprint,
        )

        use_v2 = (
            getattr(self.profile, "template_name", TEMPLATE_NAME_V2) == TEMPLATE_NAME_V2
        )
        project_name: str | None = None
        repository_name: str | None = None
        revision_sha: str | None = None
        if self.platform_gateway is not None:
            try:
                manifest = self.platform_gateway.get_manifest(
                    scope.project_id, scope.repository_id, scope.snapshot_id
                )
                raw_proj = getattr(manifest, "project_name", None)
                raw_repo = getattr(manifest, "repository_name", None)
                raw_rev = getattr(manifest, "revision_identifier", None)
                if isinstance(raw_proj, str) and raw_proj.strip():
                    project_name = raw_proj.strip()
                if isinstance(raw_repo, str) and raw_repo.strip():
                    repository_name = raw_repo.strip()
                if isinstance(raw_rev, str) and raw_rev.strip():
                    revision_sha = raw_rev.strip()
            except Exception:
                pass

        metadata = ReportMetadata(
            schema_version="2.0.0" if use_v2 else "1.0.0",
            template=TEMPLATE_NAME_V2 if use_v2 else TEMPLATE_NAME,
            report_id=report_id,
            scope=scope,
            profile=work.binding,
            captured_at=datetime.now(UTC),
            project_name=project_name,
            repository_name=repository_name,
            revision_sha=revision_sha,
            display_names_available=bool(project_name and repository_name),
            source_snapshot_digest=source_snapshot_digest,
            renderer_version=self.profile.renderer_version,
            font_version=self.profile.font_profile,
            asset_manifest_digest=font_manifest_digest,
            deterministic_mode=self.profile.deterministic_mode,
        )

        # Assemble sections (8 user-facing sections for v2; 6 for v1 compatibility)
        diag_section = DiagnosticsSection(
            title=(
                "6. Analysis Diagnostics"
                if use_v2
                else "Authoritative Analysis Diagnostics"
            ),
            diagnostics=tuple(all_diagnostics),
            empty_disclaimer=(
                "No diagnostics were recorded by the available analysis pipeline. "
                "This does not establish that the repository contains no defects "
                "or vulnerabilities."
                if use_v2
                else "No analysis diagnostics were reported for this architecture "
                "version. This indicates zero detected issues in analysis, not "
                "verified runtime correctness."
            ),
        )
        cov_section = CoverageSection(
            title=(
                "7. Coverage and Limitations"
                if use_v2
                else "Coverage, Uncertainty & Limitations"
            ),
            coverage=coverage,
        )
        prov_section = ProvenanceSection(
            title=(
                "8. Technical Appendix" if use_v2 else "Provenance, Licenses & Appendix"
            ),
            source_snapshot_digest=source_snapshot_digest,
            diagram_receipts=tuple(d.receipt for d in diagram_inputs),
            font_licenses=(
                "DejaVu 2.37: Bitstream Vera license and public-domain additions",
            ),
            font_license_notice=(FONTS_DIR / "LICENSE.dejavu.txt").read_text(
                encoding="utf-8"
            ),
            selection_policy=(
                "Architectural boundaries, infrastructure, curated components, "
                "and non-import interactions"
                if use_v2
                else "Boundary, application, and persistence elements ordered "
                "by kind and ID"
            ),
            omitted_totals=OmittedTotals(
                omitted_entities=max(
                    0,
                    inventory_data["total_entities"]
                    - len(inventory_data["selected_entities"]),
                ),
                omitted_relationships=max(
                    0,
                    inventory_data["total_relationships"]
                    - len(inventory_data["selected_relationships"]),
                ),
            ),
            source_refs=(
                inventory_data["source_refs"][:40]
                if use_v2
                else inventory_data["source_refs"]
            ),
            diagnostic_ids=(
                tuple(
                    (d.severity, d.code, str(d.diagnostic_id)) for d in all_diagnostics
                )
                if use_v2
                else ()
            ),
        )
        diagrams_section = DiagramsSection(
            title="5. Architecture Diagrams" if use_v2 else "Architecture Diagrams",
            diagram_inputs=tuple(diagram_inputs),
            placements=tuple(placements),
        )

        if use_v2:
            v2_sections = self._build_v2_sections(
                inventory_data=inventory_data,
                all_diagnostics=all_diagnostics,
                coverage=coverage,
            )
            sections: tuple[ReportSection, ...] = (
                v2_sections["overview"],
                v2_sections["system_architecture"],
                v2_sections["component_architecture"],
                v2_sections["dependencies_flows"],
                diagrams_section,
                diag_section,
                cov_section,
                prov_section,
            )
        else:
            sec1 = MetadataSection(metadata=metadata)
            sec2 = InventorySection(
                counts_by_kind=inventory_data["counts_by_kind"],
                counts_by_status=inventory_data["counts_by_status"],
                relationship_counts_by_kind=inventory_data[
                    "relationship_counts_by_kind"
                ],
                selected_entities=inventory_data["selected_entities"],
                selected_relationships=inventory_data["selected_relationships"],
                selected_count=len(inventory_data["selected_entities"]),
                omitted_count=max(
                    0,
                    inventory_data["total_entities"]
                    - len(inventory_data["selected_entities"]),
                ),
            )
            sections = (
                sec1,
                sec2,
                diagrams_section,
                diag_section,
                cov_section,
                prov_section,
            )

        report_spec = ReportSpec(
            metadata=metadata,
            sections=sections,
            diagram_inputs=tuple(diagram_inputs),
            coverage=coverage,
            report_spec_digest="",
        )
        report_spec_digest = c4_report_spec_digest(report_spec)
        report_spec = report_spec.model_copy(
            update={"report_spec_digest": report_spec_digest}
        )

        snapshot_bytes = c4_canonical_bytes(report_spec)
        snapshot_digest = hashlib.sha256(snapshot_bytes).hexdigest()
        input_snapshot = ReportInputSnapshot(
            report_spec=report_spec,
            font_assets=font_assets,
            diagram_assets=tuple(diagram_assets),
            snapshot_digest=snapshot_digest,
            snapshot_size_bytes=len(snapshot_bytes),
            captured_at=metadata.captured_at,
        )

        prepared_report = PreparedReport(
            spec=report_spec,
            font_assets=font_assets,
            page_placements=tuple(placements),
            renderer_profile_digest=self.profile.profile_digest(),
            limits_digest=self.limits.limits_digest(),
        )

        return report_spec, input_snapshot, prepared_report

    def _capture_diagnostics(
        self, analysis_id: UUID, project_id: UUID
    ) -> list[ReportDiagnostic]:
        """Offset-paged capture of all diagnostics preserving original severity."""
        captured: list[ReportDiagnostic] = []
        offset = 0
        limit = self.limits.max_source_page_size
        severity_order: dict[str, int] = {
            "critical": 0,
            "error": 1,
            "warning": 2,
            "info": 3,
        }

        while True:
            if offset >= self.limits.max_cumulative_source_rows:
                raise ReportContractError("report_limit_exceeded")
            res = self.analysis_lifecycle.list_diagnostics(
                analysis_id, project_id, limit=min(100, limit), offset=offset
            )
            items = getattr(res, "items", res) if hasattr(res, "items") else res
            if not items:
                break
            for diag in items:
                # Severity validation
                raw_sev = getattr(diag, "severity", "info")
                sev_str = str(
                    raw_sev.value if hasattr(raw_sev, "value") else raw_sev
                ).lower()
                if sev_str not in ("info", "warning", "error", "critical"):
                    raise ReportContractError("report_contract_unsupported")

                diag_id = getattr(diag, "id", None) or getattr(
                    diag, "diagnostic_id", None
                )
                if not diag_id:
                    raise ReportContractError("report_contract_unsupported")

                source_ref = ReportSourceRef(
                    source_kind="analysis_diagnostic",
                    analysis_id=analysis_id,
                    artifact_id=getattr(diag, "artifact_id", None),
                    path=getattr(diag, "artifact_path", None)
                    or getattr(diag, "path", None),
                    line=getattr(diag, "source_line", None)
                    or getattr(diag, "line", None),
                    column=getattr(diag, "source_column", None)
                    or getattr(diag, "column", None),
                )

                created_at = getattr(diag, "created_at", None) or datetime.now(UTC)
                if not hasattr(created_at, "tzinfo") or created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=UTC)

                rep_diag = ReportDiagnostic(
                    diagnostic_id=diag_id,
                    source_ref=source_ref,
                    severity=sev_str,  # type: ignore[arg-type]
                    code=str(getattr(diag, "code", "diagnostic")),
                    category=str(getattr(diag, "category", "general")),
                    scope=str(getattr(diag, "scope", "analysis")),
                    stage=str(getattr(diag, "stage", "analysis")),
                    message=str(getattr(diag, "message", "")),
                    withheld_reason=getattr(diag, "withheld_reason", None),
                    created_at=created_at,
                    retryability=str(getattr(diag, "retryability", "non_retryable")),
                    artifact_id=source_ref.artifact_id,
                    path=source_ref.path,
                    line=source_ref.line,
                    column=source_ref.column,
                )
                captured.append(rep_diag)

                if len(captured) > self.limits.max_authoritative_diagnostics:
                    msg = (
                        f"Diagnostic count exceeded ceiling of "
                        f"{self.limits.max_authoritative_diagnostics}"
                    )
                    raise ReportContractError(msg)

            if len(items) < min(100, limit):
                break
            offset += len(items)

        # Sort display order: critical, error, warning, info, then stage, code, UUID
        captured.sort(
            key=lambda d: (
                severity_order.get(d.severity, 4),
                d.stage,
                d.code,
                str(d.diagnostic_id),
            )
        )
        return captured

    def _capture_inventory(self, version_id: UUID, project_id: UUID) -> dict[str, Any]:
        """Count every public row, retain only a bounded deterministic selection."""
        version = self.architecture_query.get_version(version_id, project_id)
        analysis = self.analysis_lifecycle.get_analysis(version.analysis_id, project_id)
        totals: dict[str, int] = {}
        kind_counter: Counter[str] = Counter()
        status_counter: Counter[str] = Counter()
        rel_counter: Counter[str] = Counter()
        selections: dict[str, list[ReportSourceRef]] = {
            "entities": [],
            "relationships": [],
        }
        source_refs: list[ReportSourceRef] = []
        evidence_source_refs: list[ReportSourceRef] = []
        evidence_by_id: dict[str, str | None] = {}
        raw_entities: list[dict[str, Any]] = []
        raw_relationships: list[dict[str, Any]] = []

        def _safe_rel_path(raw_path: Any) -> str | None:
            if not isinstance(raw_path, str):
                return None
            p = raw_path.strip().replace("\\", "/")
            if not p or p.startswith("/") or p.startswith("~") or ".." in p.split("/"):
                return None
            lower = p.lower()
            if any(
                tok in lower
                for tok in (".env", "id_rsa", ".pem", "credentials", "secret")
            ):
                return None
            return p

        def _extract_ev_ids(obj: Any) -> tuple[tuple[str, ...], bool]:
            raw = getattr(obj, "evidence_ids", None)
            if raw is None:
                raw = getattr(obj, "evidence_references", None)
            if raw is None:
                return ((), getattr(obj, "evidence_count", None) is not None)
            unique = tuple(dict.fromkeys(str(eid) for eid in raw if eid))
            return (unique, True)

        calls = rows = 0
        for collection in (
            "evidence",
            "entities",
            "relationships",
            "unresolved",
            "conflicts",
        ):
            offset = 0
            total: int | None = None
            while total is None or offset < total:
                if calls >= self.limits.max_source_calls:
                    raise ReportContractError("report_limit_exceeded")
                page = getattr(self.architecture_query, "list_" + collection)(
                    version_id,
                    project_id,
                    limit=self.limits.max_source_page_size,
                    offset=offset,
                )
                calls += 1
                items = page.items
                if total is None:
                    total = page.total
                if page.total != total or (not items and offset < total):
                    raise ReportContractError("report_selection_drift")
                rows += len(items)
                if rows > self.limits.max_cumulative_source_rows:
                    raise ReportContractError("report_limit_exceeded")
                for item in items:
                    if collection == "evidence":
                        ev_lid = getattr(item, "logical_id", None) or getattr(
                            item, "evidence_id", None
                        )
                        ev_pol = getattr(item, "polarity", None)
                        if ev_lid:
                            evidence_by_id[str(ev_lid)] = (
                                str(ev_pol).lower() if ev_pol is not None else None
                            )
                        sr = getattr(item, "source_range", None)
                        sr_path = (
                            sr.get("path")
                            if isinstance(sr, dict)
                            else getattr(sr, "path", None)
                        )
                        safe_p = _safe_rel_path(getattr(item, "path", None) or sr_path)
                        if (
                            safe_p is not None
                            and len(evidence_source_refs)
                            < self.limits.max_selected_references
                        ):
                            line_num = (
                                sr.get("start_line")
                                if isinstance(sr, dict)
                                else getattr(sr, "start_line", None)
                            ) or getattr(item, "line", None)
                            evidence_source_refs.append(
                                ReportSourceRef(
                                    source_kind="evidence",
                                    architecture_version_id=version_id,
                                    logical_id=ev_lid,
                                    artifact_id=getattr(item, "artifact_id", None),
                                    source_fact_key=getattr(
                                        item, "source_fact_key", None
                                    ),
                                    path=safe_p,
                                    line=(
                                        int(line_num)
                                        if isinstance(line_num, int) and line_num > 0
                                        else None
                                    ),
                                    producer_id=getattr(item, "producer_id", None),
                                    producer_version=getattr(
                                        item, "producer_version", None
                                    ),
                                    strength=getattr(item, "strength", None),
                                    polarity=ev_pol,
                                    source_record_type=getattr(
                                        item, "source_record_type", None
                                    ),
                                )
                            )
                    if len(source_refs) < self.limits.max_selected_references:
                        names = (
                            "artifact_id",
                            "source_fact_key",
                            "producer_id",
                            "producer_version",
                            "strength",
                            "polarity",
                            "source_record_type",
                        )
                        safe_p = _safe_rel_path(getattr(item, "path", None))
                        source_refs.append(
                            ReportSourceRef(
                                source_kind=cast(
                                    ReportSourceKind,
                                    {
                                        "entities": "entity",
                                        "relationships": "relationship",
                                        "evidence": "evidence",
                                        "unresolved": "unresolved",
                                        "conflicts": "conflict",
                                    }[collection],
                                ),
                                architecture_version_id=version_id,
                                logical_id=getattr(item, "logical_id", None),
                                path=safe_p,
                                **{
                                    name: getattr(item, name)
                                    for name in names
                                    if getattr(item, name, None) is not None
                                },
                            )
                        )
                    if collection == "entities":
                        kind_counter[item.kind] += 1
                        status_counter[getattr(item, "status", "unknown")] += 1
                        ev_ids, ev_avail = _extract_ev_ids(item)
                        ev_count = (
                            len(ev_ids)
                            if getattr(item, "evidence_ids", None) is not None
                            or getattr(item, "evidence_references", None) is not None
                            else int(getattr(item, "evidence_count", 0) or 0)
                        )
                        raw_entities.append(
                            {
                                "logical_id": item.logical_id,
                                "name": getattr(item, "name", None) or item.logical_id,
                                "kind": item.kind,
                                "status": getattr(item, "status", "unknown"),
                                "namespace": tuple(
                                    getattr(item, "namespace", ()) or ()
                                ),
                                "metadata": dict(getattr(item, "metadata", {}) or {}),
                                "evidence_ids": ev_ids,
                                "evidence_count": ev_count,
                                "evidence_available": ev_avail,
                                "supporting_evidence_count": 0,
                                "conflicting_evidence_count": 0,
                            }
                        )
                    elif collection == "relationships":
                        rel_counter[item.kind] += 1
                        ev_ids, ev_avail = _extract_ev_ids(item)
                        ev_count = (
                            len(ev_ids)
                            if getattr(item, "evidence_ids", None) is not None
                            or getattr(item, "evidence_references", None) is not None
                            else int(getattr(item, "evidence_count", 0) or 0)
                        )
                        raw_relationships.append(
                            {
                                "logical_id": item.logical_id,
                                "kind": item.kind,
                                "status": getattr(item, "status", "unknown"),
                                "source_logical_id": getattr(
                                    item, "source_logical_id", ""
                                )
                                or "",
                                "target_logical_id": getattr(
                                    item, "target_logical_id", ""
                                )
                                or "",
                                "evidence_ids": ev_ids,
                                "evidence_count": ev_count,
                                "evidence_available": ev_avail,
                                "supporting_evidence_count": 0,
                                "conflicting_evidence_count": 0,
                            }
                        )
                    if collection in selections:
                        kind = item.kind
                        if collection == "entities" and kind not in {
                            "application",
                            "service",
                            "controller",
                            "component",
                            "endpoint",
                            "database",
                            "data_repository",
                            "external_service",
                            "external_api",
                            "message_broker",
                            "queue",
                            "infrastructure",
                        }:
                            continue
                        selected = selections[collection]
                        selected.append(
                            ReportSourceRef(
                                source_kind=(
                                    "entity"
                                    if collection == "entities"
                                    else "relationship"
                                ),
                                architecture_version_id=version_id,
                                artifact_id=item.id,
                                logical_id=item.logical_id,
                                source_record_type=kind,
                                namespace=getattr(item, "namespace", None),
                                source_logical_id=getattr(
                                    item, "source_logical_id", None
                                ),
                                target_logical_id=getattr(
                                    item, "target_logical_id", None
                                ),
                            )
                        )
                        selected.sort(
                            key=lambda ref: (
                                ref.source_record_type or "",
                                (ref.logical_id or "").encode("utf-8"),
                                str(ref.artifact_id),
                            )
                        )
                        del selected[self.limits.max_selected_inventory :]
                offset += len(items)
                if total == 0:
                    break
            totals[collection] = total or 0
        # Resolve supporting/conflicting polarity counts from unique evidence_ids
        for rec in (*raw_entities, *raw_relationships):
            supp = 0
            conf = 0
            for eid in rec.get("evidence_ids", ()):
                pol = evidence_by_id.get(eid)
                if pol == "supporting":
                    supp += 1
                elif pol == "conflicting":
                    conf += 1
            rec["supporting_evidence_count"] = supp
            rec["conflicting_evidence_count"] = conf

        effective_source_refs = (
            evidence_source_refs if evidence_source_refs else source_refs
        )
        completeness = getattr(analysis, "completeness", None)
        coverage = (
            None
            if completeness is None
            else AnalysisCoverage(
                **{
                    key: getattr(completeness, key)
                    for key in AnalysisCoverage.model_fields
                }
            )
        )
        return {
            "total_entities": totals["entities"],
            "total_relationships": totals["relationships"],
            "total_evidence": totals["evidence"],
            "total_unresolved": totals["unresolved"],
            "total_conflicts": totals["conflicts"],
            "analysis_status": analysis.status,
            "persisted_coverage": coverage,
            "counts_by_kind": tuple(sorted(kind_counter.items())),
            "counts_by_status": tuple(sorted(status_counter.items())),
            "relationship_counts_by_kind": tuple(sorted(rel_counter.items())),
            "selected_entities": tuple(selections["entities"]),
            "selected_relationships": tuple(selections["relationships"]),
            "source_refs": tuple(effective_source_refs),
            "raw_entities": raw_entities,
            "raw_relationships": raw_relationships,
        }

    def _build_v2_sections(
        self,
        *,
        inventory_data: dict[str, Any],
        all_diagnostics: list[ReportDiagnostic],
        coverage: ReportCoverage,
    ) -> dict[str, Any]:
        """Build user-facing Sections 1-4 from verified canonical records."""
        entities: list[dict[str, Any]] = inventory_data.get("raw_entities", [])
        relationships: list[dict[str, Any]] = inventory_data.get(
            "raw_relationships", []
        )
        ent_by_id = {e["logical_id"]: e for e in entities}

        app_kinds = {"application", "frontend_application"}
        infra_kinds = {
            "database",
            "message_broker",
            "queue",
            "external_service",
            "external_api",
        }
        apps = sorted(
            [e for e in entities if e["kind"] in app_kinds],
            key=lambda e: (e["kind"], e["name"].lower(), e["logical_id"]),
        )
        infras = sorted(
            [e for e in entities if e["kind"] in infra_kinds],
            key=lambda e: (e["kind"], e["name"].lower(), e["logical_id"]),
        )

        # Canonical containment ownership: entity logical_id -> owning app logical_id
        owner_by_entity: dict[str, str] = {}
        app_ids = {a["logical_id"] for a in apps}
        for rel in relationships:
            if rel["kind"] == "contains" and rel["source_logical_id"] in app_ids:
                owner_by_entity.setdefault(
                    rel["target_logical_id"], rel["source_logical_id"]
                )
        # Fallback only from explicit canonical application_namespace
        ns_to_app: dict[str, str] = {}
        for a in apps:
            app_ns = a["metadata"].get("application_namespace")
            if isinstance(app_ns, str) and app_ns:
                ns_to_app[app_ns] = a["logical_id"]
        for e in entities:
            if (
                e["logical_id"] not in owner_by_entity
                and e["logical_id"] not in app_ids
            ):
                app_ns = e["metadata"].get("application_namespace")
                if isinstance(app_ns, str) and app_ns in ns_to_app:
                    owner_by_entity[e["logical_id"]] = ns_to_app[app_ns]

        def ent_path(e: dict[str, Any]) -> str | None:
            p = e["metadata"].get("path")
            if isinstance(p, str) and p:
                return p
            lid = e["logical_id"]
            if "://" in lid:
                from urllib.parse import unquote

                tail = unquote(lid.rsplit("/", 1)[-1]).split("~", 1)[0]
                if "/" in tail or "." in tail:
                    return tail
            return None

        def make_rel_row(rel: dict[str, Any]) -> RelationshipSummaryRow:
            src = ent_by_id.get(rel["source_logical_id"])
            tgt = ent_by_id.get(rel["target_logical_id"])
            s_name = (
                src["name"]
                if src
                else rel["source_logical_id"].rsplit("/", 1)[-1].split("~", 1)[0]
            )
            t_name = (
                tgt["name"]
                if tgt
                else rel["target_logical_id"].rsplit("/", 1)[-1].split("~", 1)[0]
            )
            s_kind = src["kind"] if src else "unknown"
            t_kind = tgt["kind"] if tgt else "unknown"
            rk = rel["kind"]
            cat = (
                "persistence"
                if rk == "persists_to" or t_kind == "database"
                else (
                    "messaging"
                    if rk in {"produces", "consumes"}
                    or t_kind in {"queue", "message_broker", "topic"}
                    else (
                        "external"
                        if t_kind in {"external_service", "external_api"}
                        else (
                            "application"
                            if s_kind in app_kinds and t_kind in app_kinds
                            else "service"
                        )
                    )
                )
            )
            return RelationshipSummaryRow(
                source_name=s_name,
                source_kind=s_kind,
                relationship_kind=rk,
                target_name=t_name,
                target_kind=t_kind,
                status=rel["status"],
                evidence_count=rel["evidence_count"],
                supporting_evidence_count=rel.get("supporting_evidence_count", 0),
                conflicting_evidence_count=rel.get("conflicting_evidence_count", 0),
                evidence_available=rel.get("evidence_available", True),
                category=cat,
                direction_known=True,
            )

        # App overview items
        app_overview: list[AppOverviewItem] = []
        for a in apps:
            owned_count = sum(
                1 for aid in owner_by_entity.values() if aid == a["logical_id"]
            )
            app_overview.append(
                AppOverviewItem(
                    name=a["name"],
                    kind=a["kind"],
                    framework=a["metadata"].get("framework"),
                    status=a["status"],
                    component_count=owned_count,
                    source_path=ent_path(a),
                )
            )

        # Infra overview items
        infra_overview: list[InfraOverviewItem] = []
        for inf in infras:
            iid = inf["logical_id"]
            conn_apps: list[str] = []
            for rel in relationships:
                if rel["kind"] in {"contains", "imports"}:
                    continue
                other_id = (
                    rel["source_logical_id"]
                    if rel["target_logical_id"] == iid
                    else (
                        rel["target_logical_id"]
                        if rel["source_logical_id"] == iid
                        else None
                    )
                )
                if other_id:
                    owner_id = (
                        other_id
                        if other_id in app_ids
                        else owner_by_entity.get(other_id)
                    )
                    if owner_id and owner_id in ent_by_id:
                        conn_apps.append(ent_by_id[owner_id]["name"])
            infra_overview.append(
                InfraOverviewItem(
                    name=inf["name"],
                    kind=inf["kind"],
                    engine=inf["metadata"].get("database_engine")
                    or inf["metadata"].get("infrastructure_kind"),
                    status=inf["status"],
                    connected_apps=tuple(sorted(set(conn_apps))),
                )
            )

        # Architectural relationships (non-imports, non-contains)
        rel_priority = {
            "persists_to": 0,
            "produces": 1,
            "consumes": 2,
            "calls": 3,
            "routes_to": 4,
            "exposes": 5,
            "depends_on": 6,
        }
        arch_rels = sorted(
            [r for r in relationships if r["kind"] not in {"imports", "contains"}],
            key=lambda r: (
                rel_priority.get(r["kind"], 9),
                -r["evidence_count"],
                r["logical_id"],
            ),
        )
        key_interactions = tuple(make_rel_row(r) for r in arch_rels[:15])
        dep_flow_rows = tuple(make_rel_row(r) for r in arch_rels[:60])

        sev_counts = Counter(d.severity for d in all_diagnostics)
        diag_sev_tuple = tuple(
            NamedCount(name=sev, count=sev_counts.get(sev, 0))
            for sev in ("critical", "error", "warning", "info")
        )
        comp_cat_tuple = tuple(
            NamedCount(name=k, count=c) for k, c in inventory_data["counts_by_kind"]
        )

        overview_sec = OverviewSection(
            applications=tuple(app_overview),
            infrastructure=tuple(infra_overview),
            key_interactions=key_interactions,
            component_category_counts=comp_cat_tuple,
            diagnostic_severity_counts=diag_sev_tuple,
            total_entities=coverage.total_entities,
            total_relationships=coverage.total_relationships,
            total_evidence=coverage.total_evidence,
            total_unresolved=coverage.total_unresolved,
            total_conflicts=coverage.total_conflicts,
            analysis_status=coverage.analysis_status,
            is_partial=bool(
                coverage.persisted_coverage and coverage.persisted_coverage.is_partial
            ),
        )

        # Section 2: System Architecture (per-application profiles)
        app_profiles: list[ApplicationBoundaryProfile] = []
        cross_app: list[RelationshipSummaryRow] = []
        for a in apps:
            aid = a["logical_id"]
            inbound: list[RelationshipSummaryRow] = []
            outbound: list[RelationshipSummaryRow] = []
            persist: set[str] = set()
            messaging: set[str] = set()
            external: set[str] = set()
            for r in arch_rels:
                s_id = r["source_logical_id"]
                t_id = r["target_logical_id"]
                s_own = s_id if s_id in app_ids else owner_by_entity.get(s_id)
                t_own = t_id if t_id in app_ids else owner_by_entity.get(t_id)
                if s_own == aid and t_own != aid:
                    row = make_rel_row(r)
                    if len(outbound) < 12:
                        outbound.append(row)
                    tgt_ent = ent_by_id.get(t_id)
                    if tgt_ent:
                        if tgt_ent["kind"] == "database" or r["kind"] == "persists_to":
                            persist.add(tgt_ent["name"])
                        elif tgt_ent["kind"] in {
                            "queue",
                            "message_broker",
                            "topic",
                        } or r["kind"] in {"produces", "consumes"}:
                            messaging.add(tgt_ent["name"])
                        elif tgt_ent["kind"] in {"external_service", "external_api"}:
                            external.add(tgt_ent["name"])
                    if t_own in app_ids and len(cross_app) < 20:
                        cross_app.append(row)
                elif t_own == aid and s_own != aid:
                    if len(inbound) < 12:
                        inbound.append(make_rel_row(r))
            app_profiles.append(
                ApplicationBoundaryProfile(
                    name=a["name"],
                    kind=a["kind"],
                    status=a["status"],
                    framework=a["metadata"].get("framework"),
                    source_path=ent_path(a),
                    inbound_interactions=tuple(inbound),
                    outbound_interactions=tuple(outbound),
                    persistence_dependencies=tuple(sorted(persist)),
                    messaging_dependencies=tuple(sorted(messaging)),
                    external_integrations=tuple(sorted(external)),
                )
            )
        sys_sec = SystemArchitectureSection(
            applications=tuple(app_profiles),
            infrastructure=tuple(infra_overview),
            cross_app_interactions=tuple(cross_app),
        )

        # Section 3: Component Architecture
        comp_priority = {
            "controller": 0,
            "service": 1,
            "worker": 2,
            "data_repository": 3,
            "endpoint": 4,
            "component": 5,
            "configuration_component": 6,
            "module": 7,
        }
        app_comp_groups: list[ApplicationComponentGroup] = []
        for a in apps:
            aid = a["logical_id"]
            owned = [e for e in entities if owner_by_entity.get(e["logical_id"]) == aid]
            k_counts = Counter(e["kind"] for e in owned)
            curated_sorted = sorted(
                owned,
                key=lambda e: (
                    comp_priority.get(e["kind"], 9),
                    -e["evidence_count"],
                    e["name"].lower(),
                ),
            )
            curated = tuple(
                CuratedComponentRow(
                    name=e["name"],
                    kind=e["kind"],
                    status=e["status"],
                    source_path=ent_path(e),
                    evidence_count=e["evidence_count"],
                    supporting_evidence_count=e.get("supporting_evidence_count", 0),
                    conflicting_evidence_count=e.get("conflicting_evidence_count", 0),
                    evidence_available=e.get("evidence_available", True),
                )
                for e in curated_sorted[:15]
            )
            app_comp_groups.append(
                ApplicationComponentGroup(
                    application_name=a["name"],
                    application_kind=a["kind"],
                    counts_by_kind=tuple(
                        NamedCount(name=k, count=c) for k, c in sorted(k_counts.items())
                    ),
                    curated_components=curated,
                    selected_count=len(curated),
                    omitted_count=max(0, len(owned) - len(curated)),
                )
            )
        unowned_count = sum(
            1
            for e in entities
            if e["logical_id"] not in app_ids
            and e["logical_id"] not in owner_by_entity
            and e["kind"] not in infra_kinds
        )
        comp_sec = ComponentArchitectureSection(
            application_groups=tuple(app_comp_groups),
            shared_or_unowned_count=unowned_count,
        )

        deps_sec = DependenciesFlowsSection(
            rows=dep_flow_rows,
            selected_count=len(dep_flow_rows),
            omitted_count=max(0, len(arch_rels) - len(dep_flow_rows)),
        )
        return {
            "overview": overview_sec,
            "system_architecture": sys_sec,
            "component_architecture": comp_sec,
            "dependencies_flows": deps_sec,
        }

    def _compute_placements(
        self, diagram_inputs: list[ReportDiagramInput], compact: bool = True
    ) -> list[ReportDiagramPlacement]:
        """Pack readable unchanged vectors; otherwise tile at a readable scale."""
        from fractions import Fraction
        from math import ceil

        result: list[ReportDiagramPlacement] = []
        page = 1

        def minimum(d: ReportDiagramInput) -> float:
            # Frozen C2 font profile prepares regular14px/bold12px, not the
            # padded label-box height. Preserve the actual six-point floor.
            sizes = [
                12 if glyph.font == "bold" else 14
                for glyph in d.prepared_diagram.layout.glyphs
            ]
            return self.profile.min_readable_font_pt / min(sizes, default=14)

        def fit(d: ReportDiagramInput, w: int, h: int) -> float:
            b = d.prepared_diagram.layout.bounds
            return min(0.75, w / max(b.width, 1), h / max(b.height, 1))

        def emit(
            d: ReportDiagramInput,
            slot: str,
            scale: float,
            x: int,
            y: int,
            w: int,
            h: int,
            row: int | None = None,
            col: int | None = None,
            page_size: Literal["A4", "A4_LANDSCAPE", "A3_LANDSCAPE"] = "A4",
            overview_of_template: Any = None,
            tile_world_rect: tuple[int, int, int, int] | None = None,
        ) -> None:
            b = d.prepared_diagram.layout.bounds
            rational = Fraction(str(scale)).limit_denominator(1000000)
            result.append(
                ReportDiagramPlacement(
                    template=d.template,
                    reference=d.receipt.accepted.reference,
                    page_index=page,
                    slot_id=slot,
                    page_size=page_size,
                    overview_of_template=overview_of_template,
                    scale_numerator=rational.numerator,
                    scale_denominator=rational.denominator,
                    translation_mpt_x=x - int(b.x * scale),
                    translation_mpt_y=y + int(b.y * scale),
                    clip_rect=(x, y, x + w, y + h),
                    tile_row=row,
                    tile_column=col,
                    tile_world_rect=tile_world_rect,
                    caption=d.template.value.replace("_", " ").title(),
                )
            )

        i = 0
        while i < len(diagram_inputs):
            # Try a 2x2 grid, then vertical slots, consecutive templates only.
            four = diagram_inputs[i : i + 4]
            if (
                compact
                and len(four) == 4
                and all(fit(d, 245000, 310000) >= minimum(d) for d in four)
            ):
                for j, d in enumerate(four):
                    emit(
                        d,
                        "compact_grid_" + str(j),
                        fit(d, 245000, 310000),
                        36000 + (j % 2) * 270000,
                        420000 - (j // 2) * 350000,
                        245000,
                        310000,
                    )
                i += 4
                page += 1
                continue
            pair = diagram_inputs[i : i + 2]
            if (
                compact
                and len(pair) == 2
                and all(fit(d, 523000, 310000) >= minimum(d) for d in pair)
            ):
                for j, d in enumerate(pair):
                    emit(
                        d,
                        "compact_" + str(j),
                        fit(d, 523000, 310000),
                        36000,
                        420000 - j * 350000,
                        523000,
                        310000,
                    )
                i += 2
                page += 1
                continue
            d = diagram_inputs[i]
            if self.profile.template_name == "architecture_analysis_v2":
                # A4-only sizing: portrait (595.28x841.89) or landscape (841.89x595.28)
                a4p_x, a4p_y, a4p_w, a4p_h = 36000, 68000, 523276, 670000
                a4l_x, a4l_y, a4l_w, a4l_h = 36000, 68000, 769890, 435000
                portrait = fit(d, a4p_w, a4p_h)
                landscape_s = fit(d, a4l_w, a4l_h)
                b = d.prepared_diagram.layout.bounds
                small_overview_fits = (
                    d.template == DiagramTemplate.OVERVIEW
                    and len(d.prepared_diagram.layout.nodes) <= 12
                    and max(portrait, landscape_s) >= 0.30
                )
                if max(portrait, landscape_s) >= minimum(d) or small_overview_fits:
                    wide = landscape_s >= portrait
                    s_fit = landscape_s if wide else portrait
                    box_x, box_y = (a4l_x, a4l_y) if wide else (a4p_x, a4p_y)
                    box_w, box_h = (a4l_w, a4l_h) if wide else (a4p_w, a4p_h)
                    pad_x = int((box_w - b.width * s_fit) / 2)
                    pad_y = int((box_h - b.height * s_fit) / 2)
                    emit(
                        d,
                        "full_landscape" if wide else "full_page",
                        s_fit,
                        box_x,
                        box_y,
                        box_w,
                        box_h,
                        page_size="A4_LANDSCAPE" if wide else "A4",
                    )
                    p_last = result[-1]
                    result[-1] = p_last.model_copy(
                        update={
                            "translation_mpt_x": box_x + pad_x - int(b.x * s_fit),
                            "translation_mpt_y": box_y - pad_y + int(b.y * s_fit),
                        }
                    )
                    page += 1
                else:
                    # Occupancy-aware A4 Landscape Atlas
                    ov_scale = landscape_s
                    ov_pad_x = int((a4l_w - b.width * ov_scale) / 2)
                    ov_pad_y = int((a4l_h - b.height * ov_scale) / 2)
                    emit(
                        d,
                        "overview_page",
                        ov_scale,
                        a4l_x,
                        a4l_y,
                        a4l_w,
                        a4l_h,
                        page_size="A4_LANDSCAPE",
                        overview_of_template=d.template,
                    )
                    p_ov = result[-1]
                    result[-1] = p_ov.model_copy(
                        update={
                            "translation_mpt_x": a4l_x + ov_pad_x - int(b.x * ov_scale),
                            "translation_mpt_y": a4l_y - ov_pad_y + int(b.y * ov_scale),
                        }
                    )
                    page += 1

                    step_x = a4l_w - 40000
                    step_y = a4l_h - 40000
                    max_tile_w = a4l_w + (self.profile.max_tile_columns - 1) * step_x
                    max_tile_h = a4l_h + (self.profile.max_tile_rows - 1) * step_y
                    scale = min(
                        minimum(d),
                        max_tile_w / max(b.width, 1),
                        max_tile_h / max(b.height, 1),
                    )
                    tiles = self._plan_a4_atlas_tiles(
                        d.prepared_diagram.layout, scale, a4l_w, a4l_h, 40000
                    )
                    if len(tiles) + len(result) > self.limits.max_diagram_tiles:
                        raise ReportContractError("report_limit_exceeded")
                    for tidx, (wx0, wy0, wx1, wy1) in enumerate(tiles):
                        pad_x = max(0, int((a4l_w - (wx1 - wx0) * scale) / 2))
                        pad_y = max(0, int((a4l_h - (wy1 - wy0) * scale) / 2))
                        emit(
                            d,
                            "tile",
                            scale,
                            a4l_x,
                            a4l_y,
                            a4l_w,
                            a4l_h,
                            row=tidx,
                            col=0,
                            page_size="A4_LANDSCAPE",
                            tile_world_rect=(wx0, wy0, wx1, wy1),
                        )
                        p_tile = result[-1]
                        result[-1] = p_tile.model_copy(
                            update={
                                "translation_mpt_x": a4l_x + pad_x - int(wx0 * scale),
                                "translation_mpt_y": a4l_y - pad_y + int(wy0 * scale),
                            }
                        )
                        page += 1
            else:
                portrait = fit(d, 523000, 650000)
                landscape = fit(d, 769000, 400000)
                if max(portrait, landscape) >= minimum(d):
                    wide = landscape > portrait
                    emit(
                        d,
                        "full_landscape" if wide else "full_page",
                        landscape if wide else portrait,
                        36000,
                        90000,
                        769000 if wide else 523000,
                        400000 if wide else 650000,
                        page_size="A4_LANDSCAPE" if wide else "A4",
                    )
                    page += 1
                else:
                    b = d.prepared_diagram.layout.bounds
                    max_tile_w = 523000 + (self.profile.max_tile_columns - 1) * 503000
                    max_tile_h = 650000 + (self.profile.max_tile_rows - 1) * 630000
                    scale = min(
                        minimum(d),
                        max_tile_w / max(b.width, 1),
                        max_tile_h / max(b.height, 1),
                    )
                    width, height = b.width * scale, b.height * scale
                    columns = max(1, ceil(max(0, width - 523000) / 503000) + 1)
                    rows = max(1, ceil(max(0, height - 650000) / 630000) + 1)
                    if (
                        columns > self.profile.max_tile_columns
                        or rows > self.profile.max_tile_rows
                    ):
                        raise ReportContractError("report_limit_exceeded")
                    if rows * columns + len(result) > self.limits.max_diagram_tiles:
                        raise ReportContractError("report_limit_exceeded")
                    for row in range(rows):
                        for col in range(columns):
                            emit(
                                d, "tile", scale, 36000, 90000, 523000, 650000, row, col
                            )
                            p = result[-1]
                            result[-1] = p.model_copy(
                                update={
                                    "translation_mpt_x": p.translation_mpt_x
                                    - col * 503000,
                                    "translation_mpt_y": p.translation_mpt_y
                                    + row * 630000,
                                }
                            )
                            page += 1
            i += 1
        return result

    @staticmethod
    def _plan_a4_atlas_tiles(
        layout: Any,
        scale: float,
        tile_w: int,
        tile_h: int,
        gutter_mpt: int,
    ) -> list[tuple[int, int, int, int]]:
        """Partition diagram layout into occupancy-aware A4 landscape world tiles."""
        from math import ceil

        b = layout.bounds
        view_w = max(1, int(tile_w / scale))
        view_h = max(1, int(tile_h / scale))
        gutter_w = max(0, int(gutter_mpt / scale))

        node_boxes: list[tuple[int, int, int, int]] = [
            (n.box.x, n.box.y, n.box.x + n.box.width, n.box.y + n.box.height)
            for n in layout.nodes
        ]
        group_boxes: list[tuple[int, int, int, int]] = [
            (g.box.x, g.box.y, g.box.x + g.box.width, g.box.y + g.box.height)
            for g in layout.groups
        ]
        route_boxes: list[tuple[int, int, int, int]] = []
        for route in layout.routes:
            xs: list[int] = []
            ys: list[int] = []
            for sec in route.sections:
                xs.extend([sec.start.x, sec.end.x, *(pt.x for pt in sec.bends)])
                ys.extend([sec.start.y, sec.end.y, *(pt.y for pt in sec.bends)])
            if xs and ys:
                route_boxes.append((min(xs), min(ys), max(xs), max(ys)))

        all_boxes = node_boxes + group_boxes + route_boxes
        if not all_boxes:
            return [(b.x, b.y, b.x + b.width, b.y + b.height)]

        occ_x0 = min(box[0] for box in all_boxes)
        occ_y0 = min(box[1] for box in all_boxes)
        occ_x1 = max(box[2] for box in all_boxes)
        occ_y1 = max(box[3] for box in all_boxes)
        occ_w = max(1, occ_x1 - occ_x0)
        occ_h = max(1, occ_y1 - occ_y0)

        step_x = max(1, view_w - gutter_w)
        step_y = max(1, view_h - gutter_w)
        cols = max(1, ceil(max(0, occ_w - view_w) / step_x) + 1)
        rows = max(1, ceil(max(0, occ_h - view_h) / step_y) + 1)

        small_group_boxes = [
            gb
            for gb in group_boxes
            if (gb[2] - gb[0]) <= view_w and (gb[3] - gb[1]) <= view_h
        ]
        avoid_boxes = [*node_boxes, *small_group_boxes]

        def _snap_split(pos: int, axis: int) -> int:
            best_pos = pos
            best_hits = sum(1 for box in avoid_boxes if box[axis] < pos < box[axis + 2])
            if best_hits == 0:
                return pos
            search_r = (view_w if axis == 0 else view_h) // 4
            for frac in range(-12, 13):
                cand = pos + (frac * search_r) // 12
                hits = sum(1 for box in avoid_boxes if box[axis] < cand < box[axis + 2])
                if hits < best_hits or (
                    hits == best_hits and abs(cand - pos) < abs(best_pos - pos)
                ):
                    best_hits = hits
                    best_pos = cand
            return best_pos

        x_splits = [occ_x0]
        for c_idx in range(1, cols):
            x_splits.append(_snap_split(occ_x0 + c_idx * step_x, 0))
        x_splits.append(occ_x1)

        y_splits = [occ_y0]
        for r_idx in range(1, rows):
            y_splits.append(_snap_split(occ_y0 + r_idx * step_y, 1))
        y_splits.append(occ_y1)

        def _center_in(
            box: tuple[int, int, int, int], tile: tuple[int, int, int, int]
        ) -> bool:
            cx = (box[0] + box[2]) / 2
            cy = (box[1] + box[3]) / 2
            return tile[0] <= cx <= tile[2] and tile[1] <= cy <= tile[3]

        def _intersects(
            a: tuple[int, int, int, int], b_box: tuple[int, int, int, int]
        ) -> bool:
            return (
                a[0] < b_box[2]
                and a[2] > b_box[0]
                and a[1] < b_box[3]
                and a[3] > b_box[1]
            )

        kept: list[tuple[int, int, int, int]] = []
        for r_idx in range(rows):
            for c_idx in range(cols):
                tx0 = max(occ_x0, x_splits[c_idx] - (gutter_w // 3 if c_idx > 0 else 0))
                ty0 = max(occ_y0, y_splits[r_idx] - (gutter_w // 3 if r_idx > 0 else 0))
                tx1 = min(
                    occ_x1,
                    x_splits[c_idx + 1] + (gutter_w // 3 if c_idx + 1 < cols else 0),
                )
                ty1 = min(
                    occ_y1,
                    y_splits[r_idx + 1] + (gutter_w // 3 if r_idx + 1 < rows else 0),
                )
                if tx1 - tx0 > view_w:
                    tx1 = tx0 + view_w
                if ty1 - ty0 > view_h:
                    ty1 = ty0 + view_h
                cand = (tx0, ty0, tx1, ty1)
                has_node = any(_center_in(nb, cand) for nb in node_boxes)
                has_group = any(_center_in(gb, cand) for gb in small_group_boxes) or (
                    any(_center_in(gb, cand) for gb in group_boxes)
                    if not node_boxes
                    else False
                )
                if has_node or has_group:
                    # Center narrow clusters inside view_w x view_h
                    tile_boxes = [nb for nb in avoid_boxes if _center_in(nb, cand)]
                    if tile_boxes:
                        bx0 = min(b[0] for b in tile_boxes)
                        bx1 = max(b[2] for b in tile_boxes)
                        if bx1 - bx0 <= view_w:
                            cx_mid = (bx0 + bx1) // 2
                            tx0_c = max(
                                occ_x0, min(occ_x1 - view_w, cx_mid - view_w // 2)
                            )
                            tx1_c = min(occ_x1, tx0_c + view_w)
                            if tx0_c <= bx0 and bx1 <= tx1_c:
                                cand = (tx0_c, cand[1], tx1_c, cand[3])
                    # Expand gently within view_w x view_h to keep centered boxes whole
                    for nb in avoid_boxes:
                        if _center_in(nb, cand):
                            nx0 = min(cand[0], nb[0])
                            ny0 = min(cand[1], nb[1])
                            nx1 = max(cand[2], nb[2])
                            ny1 = max(cand[3], nb[3])
                            if nx1 - nx0 <= view_w and ny1 - ny0 <= view_h:
                                cand = (nx0, ny0, nx1, ny1)
                    kept.append(cand)

        if not kept:
            kept.append(
                (
                    occ_x0,
                    occ_y0,
                    min(occ_x1, occ_x0 + view_w),
                    min(occ_y1, occ_y0 + view_h),
                )
            )

        # Merge sparse adjacent tiles whose union fits within one A4 landscape viewport
        merged = True
        while merged and len(kept) > 1:
            merged = False
            for idx_a in range(len(kept)):
                a = kept[idx_a]
                for idx_b in range(idx_a + 1, len(kept)):
                    b_tile = kept[idx_b]
                    ux0 = min(a[0], b_tile[0])
                    uy0 = min(a[1], b_tile[1])
                    ux1 = max(a[2], b_tile[2])
                    uy1 = max(a[3], b_tile[3])
                    if ux1 - ux0 <= view_w and uy1 - uy0 <= view_h:
                        kept[idx_a] = (ux0, uy0, ux1, uy1)
                        kept.pop(idx_b)
                        merged = True
                        break
                if merged:
                    break

        # Guarantee 100% node & route coverage
        for nb in node_boxes:
            if not any(_intersects(nb, t) for t in kept):
                cx = (nb[0] + nb[2]) // 2
                cy = (nb[1] + nb[3]) // 2
                kx0 = max(occ_x0, cx - view_w // 2)
                ky0 = max(occ_y0, cy - view_h // 2)
                kept.append(
                    (kx0, ky0, min(occ_x1, kx0 + view_w), min(occ_y1, ky0 + view_h))
                )

        kept.sort(key=lambda t: (t[1], t[0]))
        return kept
