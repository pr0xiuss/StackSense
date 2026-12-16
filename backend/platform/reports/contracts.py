"""Closed C4 v1 schemas for Architecture Analysis Report.

These immutable values define the report specification, preparation,
diagram embedding placements, coverage, provenance, and artifact manifests.
Constructing a value is never proof of physical sealing or publication.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from backend.platform.delivery.api_contracts import WorkSummary
from backend.platform.delivery.artifacts import VerifiedArtifactHandle
from backend.platform.delivery.contracts import (
    ArtifactReference,
    DiagramTemplate,
    HandlerProfile,
    PublicationReceipt,
    VersionScope,
)
from backend.platform.diagrams.contracts import Coverage, PreparedDiagram

C4_VERSION: Literal["1.0.0"] = "1.0.0"
REPORT_TYPE: Literal["architecture_analysis"] = "architecture_analysis"
TEMPLATE_NAME: Literal["architecture_analysis_v1"] = "architecture_analysis_v1"
TEMPLATE_NAME_V2: Literal["architecture_analysis_v2"] = "architecture_analysis_v2"

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NonnegativeInt = Annotated[StrictInt, Field(ge=0)]
PositiveInt = Annotated[StrictInt, Field(gt=0)]

ReportSourceKind = Literal[
    "analysis_diagnostic",
    "entity",
    "relationship",
    "evidence",
    "unresolved",
    "conflict",
]

ReportDiagnosticSeverity = Literal[
    "info",
    "warning",
    "error",
    "critical",
]

ReportSectionKind = Literal[
    "metadata",
    "inventory",
    "overview",
    "system_architecture",
    "component_architecture",
    "dependencies_flows",
    "diagrams",
    "diagnostics",
    "coverage",
    "provenance",
]


class ReportContractError(ValueError):
    """Raised on invalid report contract invariants."""


class FrozenReportModel(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        revalidate_instances="always",
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )

    @field_validator("*", mode="after")
    @classmethod
    def valid_unicode(cls, value: object) -> object:
        if isinstance(value, str):
            value.encode("utf-8", errors="strict")
        return value

    @classmethod
    def from_bytes(cls, data: bytes, *, max_bytes: int | None = None) -> Self:
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("size_bytes_exceeded")
        import json

        def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate C4 JSON key")
                result[key] = value
            return result

        json.loads(data, object_pairs_hook=unique)
        return cls.model_validate_json(data)

    def to_bytes(self) -> bytes:
        from backend.platform.reports.model import c4_canonical_bytes

        return c4_canonical_bytes(type(self).model_validate(self))


class ReportSourceRef(FrozenReportModel):
    """Reference to an authoritative source record or evidence item."""

    source_kind: ReportSourceKind
    analysis_id: UUID | None = None
    architecture_version_id: UUID | None = None
    source_record_type: str | None = None
    artifact_id: UUID | None = None
    source_fact_key: str | None = None
    path: str | None = None
    line: int | None = None
    column: int | None = None
    logical_id: str | None = None
    producer_id: str | None = None
    producer_version: str | None = None
    strength: str | None = None
    polarity: str | None = None
    namespace: tuple[str, ...] | None = None
    source_logical_id: str | None = None
    target_logical_id: str | None = None

    @field_validator("path")
    @classmethod
    def safe_path(cls, path: str | None) -> str | None:
        if path is not None and (
            path.startswith(("/", "\\"))
            or ":" in path
            or ".." in path.replace("\\", "/").split("/")
        ):
            raise ReportContractError("unsafe source path")
        return path


class ReportDiagnostic(FrozenReportModel):
    """Authoritative analysis diagnostic preserved verbatim with original severity."""

    diagnostic_id: UUID
    source_ref: ReportSourceRef
    severity: ReportDiagnosticSeverity
    code: str
    category: str
    scope: str
    stage: str
    message: str
    withheld_reason: str | None = None
    created_at: AwareDatetime
    retryability: str
    artifact_id: UUID | None = None
    path: str | None = None
    line: int | None = None
    column: int | None = None
    evidence_refs: tuple[ReportSourceRef, ...] = ()

    @field_validator("created_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class AnalysisCoverage(FrozenReportModel):
    analyzed_files_count: NonnegativeInt
    unsupported_files_count: NonnegativeInt
    failed_files_count: NonnegativeInt
    excluded_files_count: NonnegativeInt
    is_partial: bool


class DiagramProvenance(FrozenReportModel):
    diagram_id: str
    template: DiagramTemplate


class OmittedTotals(FrozenReportModel):
    omitted_entities: NonnegativeInt = 0
    omitted_relationships: NonnegativeInt = 0


class ReportCoverage(FrozenReportModel):
    """Canonical and analysis completeness metrics and explicit selection counts."""

    total_entities: NonnegativeInt
    total_relationships: NonnegativeInt
    total_evidence: NonnegativeInt
    total_unresolved: NonnegativeInt
    total_conflicts: NonnegativeInt

    analysis_status: str
    persisted_coverage: AnalysisCoverage | None = None

    selected_inventory_count: NonnegativeInt
    omitted_inventory_count: NonnegativeInt
    selected_diagnostic_count: NonnegativeInt
    omitted_diagnostic_count: NonnegativeInt
    selected_reference_count: NonnegativeInt
    omitted_reference_count: NonnegativeInt

    diagnostic_cap_indicated: bool | None = None
    limitation_codes: tuple[str, ...] = ()


class ReportMetadata(FrozenReportModel):
    """Top-level immutable report provenance and scope identity."""

    c4_version: Literal["1.0.0"] = C4_VERSION
    schema_version: Literal["1.0.0", "2.0.0"] = "1.0.0"
    template: Literal["architecture_analysis_v1", "architecture_analysis_v2"] = (
        TEMPLATE_NAME
    )
    report_type: Literal["architecture_analysis"] = REPORT_TYPE
    report_id: UUID
    scope: VersionScope
    profile: HandlerProfile
    captured_at: AwareDatetime

    project_name: str | None = None
    repository_name: str | None = None
    revision_sha: str | None = None
    display_names_available: bool = False

    source_snapshot_digest: Digest
    renderer_version: str
    font_version: str
    asset_manifest_digest: Digest
    deterministic_mode: str = "pinned_canonical_v1"

    @field_validator("captured_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class ReportDiagramInput(FrozenReportModel):
    """Complete prepared diagram input matching publication receipt."""

    receipt: PublicationReceipt
    scope: VersionScope
    template: DiagramTemplate
    schema_version: Literal["1.0.0"] = "1.0.0"
    profile: HandlerProfile
    semantic_digest: Digest
    layout_digest: Digest
    member_digests: tuple[tuple[str, str], ...]
    coverage: Coverage
    provenance: DiagramProvenance
    prepared_diagram: PreparedDiagram

    @model_validator(mode="after")
    def validate_diagram_match(self) -> ReportDiagramInput:
        if self.template != self.receipt.accepted.reference.binding.slot.template:
            raise ReportContractError("Diagram template mismatch with receipt")
        if self.scope != self.receipt.accepted.reference.scope:
            raise ReportContractError("Diagram scope mismatch with receipt")
        if self.semantic_digest != self.prepared_diagram.spec.semantic_digest:
            raise ReportContractError("Semantic digest mismatch")
        if self.layout_digest != self.prepared_diagram.layout.layout_digest:
            raise ReportContractError("Layout digest mismatch")
        ref = self.receipt.accepted.reference
        if (
            self.prepared_diagram.descriptor.reference != ref
            or self.profile != ref.binding
            or self.scope != self.prepared_diagram.descriptor.manifest.scope
            or self.coverage != self.prepared_diagram.spec.coverage
            or self.member_digests
            != tuple(
                (m.member, m.sha256)
                for m in self.prepared_diagram.descriptor.manifest.members
            )
        ):
            raise ReportContractError("Diagram descriptor binding mismatch")
        return self


class ReportDiagramPlacement(FrozenReportModel):
    """PDF-presentation-only placement record for an embedded diagram."""

    template: DiagramTemplate
    reference: ArtifactReference
    page_index: PositiveInt
    slot_id: str
    scale_numerator: PositiveInt
    scale_denominator: PositiveInt
    translation_mpt_x: int
    translation_mpt_y: int
    clip_rect: tuple[int, int, int, int]
    tile_row: NonnegativeInt | None = None
    tile_column: NonnegativeInt | None = None
    tile_world_rect: tuple[int, int, int, int] | None = None
    caption: str = ""
    page_size: Literal["A4", "A4_LANDSCAPE", "A3_LANDSCAPE"] = "A4"
    overview_of_template: DiagramTemplate | None = None

    @model_validator(mode="after")
    def validate_clip_rect(self) -> ReportDiagramPlacement:
        min_x, min_y, max_x, max_y = self.clip_rect
        if min_x > max_x or min_y > max_y:
            raise ReportContractError("Invalid clip rectangle coordinates")
        return self


class MetadataSection(FrozenReportModel):
    section_kind: Literal["metadata"] = "metadata"
    title: str = "Executive Metadata & Cover"
    metadata: ReportMetadata


class InventorySection(FrozenReportModel):
    section_kind: Literal["inventory"] = "inventory"
    title: str = "Architecture Inventory & Boundaries"
    counts_by_kind: tuple[tuple[str, int], ...]
    counts_by_status: tuple[tuple[str, int], ...]
    relationship_counts_by_kind: tuple[tuple[str, int], ...]
    selected_entities: tuple[ReportSourceRef, ...]
    selected_relationships: tuple[ReportSourceRef, ...]
    selected_count: NonnegativeInt
    omitted_count: NonnegativeInt


class DiagramsSection(FrozenReportModel):
    section_kind: Literal["diagrams"] = "diagrams"
    title: str = "Architecture Diagrams"
    diagram_inputs: tuple[ReportDiagramInput, ...]
    placements: tuple[ReportDiagramPlacement, ...]


class DiagnosticsSection(FrozenReportModel):
    section_kind: Literal["diagnostics"] = "diagnostics"
    title: str = "Authoritative Analysis Diagnostics"
    diagnostics: tuple[ReportDiagnostic, ...]
    empty_disclaimer: str = (
        "No analysis diagnostics were reported for this architecture version. "
        "This indicates zero detected issues in analysis, "
        "not verified runtime correctness."
    )


class CoverageSection(FrozenReportModel):
    section_kind: Literal["coverage"] = "coverage"
    title: str = "Coverage, Uncertainty & Limitations"
    coverage: ReportCoverage


class NamedCount(FrozenReportModel):
    name: str
    count: NonnegativeInt


class AppOverviewItem(FrozenReportModel):
    name: str
    kind: str
    framework: str | None = None
    status: str
    component_count: NonnegativeInt = 0
    source_path: str | None = None


class InfraOverviewItem(FrozenReportModel):
    name: str
    kind: str
    engine: str | None = None
    status: str
    connected_apps: tuple[str, ...] = ()


class RelationshipSummaryRow(FrozenReportModel):
    source_name: str
    source_kind: str
    relationship_kind: str
    target_name: str
    target_kind: str
    status: str
    evidence_count: NonnegativeInt = 0
    supporting_evidence_count: NonnegativeInt = 0
    conflicting_evidence_count: NonnegativeInt = 0
    evidence_available: bool = True
    category: str = "general"
    direction_known: bool = True


class OverviewSection(FrozenReportModel):
    section_kind: Literal["overview"] = "overview"
    title: str = "1. Architecture at a Glance"
    applications: tuple[AppOverviewItem, ...] = ()
    infrastructure: tuple[InfraOverviewItem, ...] = ()
    key_interactions: tuple[RelationshipSummaryRow, ...] = ()
    component_category_counts: tuple[NamedCount, ...] = ()
    diagnostic_severity_counts: tuple[NamedCount, ...] = ()
    total_entities: NonnegativeInt = 0
    total_relationships: NonnegativeInt = 0
    total_evidence: NonnegativeInt = 0
    total_unresolved: NonnegativeInt = 0
    total_conflicts: NonnegativeInt = 0
    analysis_status: str = "completed"
    is_partial: bool = False


class ApplicationBoundaryProfile(FrozenReportModel):
    name: str
    kind: str
    status: str
    framework: str | None = None
    source_path: str | None = None
    inbound_interactions: tuple[RelationshipSummaryRow, ...] = ()
    outbound_interactions: tuple[RelationshipSummaryRow, ...] = ()
    persistence_dependencies: tuple[str, ...] = ()
    messaging_dependencies: tuple[str, ...] = ()
    external_integrations: tuple[str, ...] = ()


class SystemArchitectureSection(FrozenReportModel):
    section_kind: Literal["system_architecture"] = "system_architecture"
    title: str = "2. System Architecture"
    applications: tuple[ApplicationBoundaryProfile, ...] = ()
    infrastructure: tuple[InfraOverviewItem, ...] = ()
    cross_app_interactions: tuple[RelationshipSummaryRow, ...] = ()


class CuratedComponentRow(FrozenReportModel):
    name: str
    kind: str
    status: str
    source_path: str | None = None
    evidence_count: NonnegativeInt = 0
    supporting_evidence_count: NonnegativeInt = 0
    conflicting_evidence_count: NonnegativeInt = 0
    evidence_available: bool = True


class ApplicationComponentGroup(FrozenReportModel):
    application_name: str
    application_kind: str
    counts_by_kind: tuple[NamedCount, ...] = ()
    curated_components: tuple[CuratedComponentRow, ...] = ()
    selected_count: NonnegativeInt = 0
    omitted_count: NonnegativeInt = 0


class ComponentArchitectureSection(FrozenReportModel):
    section_kind: Literal["component_architecture"] = "component_architecture"
    title: str = "3. Component Architecture"
    application_groups: tuple[ApplicationComponentGroup, ...] = ()
    shared_or_unowned_count: NonnegativeInt = 0


class DependenciesFlowsSection(FrozenReportModel):
    section_kind: Literal["dependencies_flows"] = "dependencies_flows"
    title: str = "4. Dependencies and Data Flows"
    rows: tuple[RelationshipSummaryRow, ...] = ()
    selected_count: NonnegativeInt = 0
    omitted_count: NonnegativeInt = 0
    static_disclaimer: str = (
        "All dependencies and data flows reflect statically established source "
        "relationships, not observed runtime traffic."
    )


class ProvenanceSection(FrozenReportModel):
    section_kind: Literal["provenance"] = "provenance"
    title: str = "Provenance, Licenses & Appendix"
    source_snapshot_digest: Digest
    diagram_receipts: tuple[PublicationReceipt, ...]
    font_licenses: tuple[str, ...]
    selection_policy: str
    omitted_totals: OmittedTotals
    source_refs: tuple[ReportSourceRef, ...] = ()
    font_license_notice: str = ""
    diagnostic_ids: tuple[tuple[str, str, str], ...] = ()


ReportSection = Annotated[
    MetadataSection
    | InventorySection
    | OverviewSection
    | SystemArchitectureSection
    | ComponentArchitectureSection
    | DependenciesFlowsSection
    | DiagramsSection
    | DiagnosticsSection
    | CoverageSection
    | ProvenanceSection,
    Field(discriminator="section_kind"),
]


class ReportSpec(FrozenReportModel):
    """Closed deterministic architecture analysis report specification."""

    c4_version: Literal["1.0.0"] = C4_VERSION
    report_type: Literal["architecture_analysis"] = REPORT_TYPE
    metadata: ReportMetadata
    sections: tuple[ReportSection, ...]
    diagram_inputs: tuple[ReportDiagramInput, ...]
    coverage: ReportCoverage
    report_spec_digest: str = ""

    @model_validator(mode="after")
    def validate_spec_structure(self) -> ReportSpec:
        if self.metadata.template == TEMPLATE_NAME_V2:
            expected_sections: tuple[str, ...] = (
                "overview",
                "system_architecture",
                "component_architecture",
                "dependencies_flows",
                "diagrams",
                "diagnostics",
                "coverage",
                "provenance",
            )
        else:
            expected_sections = (
                "metadata",
                "inventory",
                "diagrams",
                "diagnostics",
                "coverage",
                "provenance",
            )
        actual_sections = tuple(s.section_kind for s in self.sections)
        if actual_sections != expected_sections:
            raise ReportContractError(
                f"Sections must be exactly {expected_sections}, got {actual_sections}"
            )

        if len(self.diagram_inputs) != 4:
            raise ReportContractError("ReportSpec requires exactly four diagram inputs")

        ordered_templates = (
            DiagramTemplate.OVERVIEW,
            DiagramTemplate.COMPONENT,
            DiagramTemplate.DEPENDENCY,
            DiagramTemplate.DATA_FLOW,
        )
        actual_templates = tuple(d.template for d in self.diagram_inputs)
        if actual_templates != ordered_templates:
            msg = (
                f"Diagram inputs must be in fixed order {ordered_templates}, "
                f"got {actual_templates}"
            )
            raise ReportContractError(msg)
        for diagram in self.diagram_inputs:
            if diagram.scope != self.metadata.scope:
                raise ReportContractError("Report diagram scope mismatch")
        diagrams = next(s for s in self.sections if s.section_kind == "diagrams")
        coverage = next(s for s in self.sections if s.section_kind == "coverage")
        provenance = next(s for s in self.sections if s.section_kind == "provenance")
        if self.metadata.template == TEMPLATE_NAME:
            metadata = self.sections[0]
            if (
                not isinstance(metadata, MetadataSection)
                or metadata.metadata != self.metadata
            ):
                raise ReportContractError("Report section binding mismatch")
        if (
            not isinstance(diagrams, DiagramsSection)
            or diagrams.diagram_inputs != self.diagram_inputs
            or not isinstance(coverage, CoverageSection)
            or coverage.coverage != self.coverage
            or not isinstance(provenance, ProvenanceSection)
            or provenance.diagram_receipts
            != tuple(d.receipt for d in self.diagram_inputs)
            or provenance.source_snapshot_digest != self.metadata.source_snapshot_digest
        ):
            raise ReportContractError("Report section binding mismatch")
        if self.report_spec_digest:
            from backend.platform.reports.model import c4_report_spec_digest

            if self.report_spec_digest != c4_report_spec_digest(self):
                raise ReportContractError("Report spec digest mismatch")
        return self


class ReportInputSnapshot(FrozenReportModel):
    """Internal serializable snapshot of all inputs required to render the report."""

    report_spec: ReportSpec
    font_assets: tuple[tuple[str, str, bytes], ...]  # (filename, sha256, bytes)
    diagram_assets: tuple[tuple[str, str, bytes], ...]  # (diagram_id, sha256, bytes)
    snapshot_digest: Digest
    snapshot_size_bytes: NonnegativeInt
    captured_at: AwareDatetime

    @model_validator(mode="after")
    def integrity(self) -> Self:
        import hashlib

        if self.snapshot_digest != hashlib.sha256(
            self.report_spec.to_bytes()
        ).hexdigest() or self.snapshot_size_bytes != len(self.report_spec.to_bytes()):
            raise ReportContractError("report snapshot integrity mismatch")
        for _, sha, data in (*self.font_assets, *self.diagram_assets):
            if hashlib.sha256(data).hexdigest() != sha:
                raise ReportContractError("report snapshot asset mismatch")
        return self

    @field_validator("captured_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class PreparedReport(FrozenReportModel):
    """Immutable bundle passed to the isolated renderer."""

    spec: ReportSpec
    font_assets: tuple[tuple[str, str, bytes], ...]
    page_placements: tuple[ReportDiagramPlacement, ...]
    renderer_profile_digest: Digest
    limits_digest: Digest

    @model_validator(mode="after")
    def placement_binding(self) -> Self:
        section = next(
            (s for s in self.spec.sections if isinstance(s, DiagramsSection)), None
        )
        if section is None or self.page_placements != section.placements:
            raise ReportContractError("report placement binding mismatch")
        return self


class RenderedReport(FrozenReportModel):
    """Result of PDF rendering before sealing and verification."""

    media_type: Literal["application/pdf"] = "application/pdf"
    pdf_bytes: bytes = Field(exclude=True)
    sha256: Digest
    size_bytes: NonnegativeInt
    page_count: PositiveInt
    report_spec_digest: Digest
    renderer_profile_digest: Digest
    validation_version: Literal["1.0.0"] = "1.0.0"

    @model_validator(mode="after")
    def bytes_match(self) -> Self:
        import hashlib

        if (
            len(self.pdf_bytes) != self.size_bytes
            or hashlib.sha256(self.pdf_bytes).hexdigest() != self.sha256
        ):
            raise ReportContractError("rendered report integrity mismatch")
        return self


class ReportArtifactMember(FrozenReportModel):
    """Member descriptor for sealed report artifact bundle."""

    member: Literal["spec", "pdf"]
    file_name: str
    media_type: str
    schema_version: Literal["1.0.0"] = "1.0.0"
    size_bytes: NonnegativeInt
    sha256: Digest


class ReportArtifactManifest(FrozenReportModel):
    """Top-level sealed report manifest describing the immutable artifact."""

    artifact_schema_version: Literal["1.0.0"] = "1.0.0"
    scope: VersionScope
    binding: HandlerProfile
    input_fingerprint: Digest

    attempt_id: UUID
    work_id: UUID
    run_id: UUID
    candidate_id: UUID
    fence_token: PositiveInt
    epoch: UUID

    resource_id: UUID
    generation_id: UUID
    artifact_id: UUID

    source_snapshot_digest: Digest
    report_spec_digest: Digest
    render_fingerprint: Digest

    diagram_receipt_ids: tuple[UUID, ...]
    diagram_member_digests: tuple[str, ...]
    page_placement_digest: Digest
    page_count: PositiveInt

    members: tuple[ReportArtifactMember, ...]
    verification_version: Literal["1.0.0"] = "1.0.0"

    @model_validator(mode="after")
    def members_binding(self) -> Self:
        if tuple((m.member, m.file_name, m.media_type) for m in self.members) != (
            ("spec", "report-spec.json", "application/json"),
            ("pdf", "report.pdf", "application/pdf"),
        ):
            raise ReportContractError("report member allowlist mismatch")
        if (
            self.candidate_id != self.generation_id
            or len(self.diagram_receipt_ids) != 4
            or len(set(self.diagram_receipt_ids)) != 4
            or len(self.diagram_member_digests) != 4
        ):
            raise ReportContractError("report manifest binding mismatch")
        return self

    def to_bytes(self) -> bytes:
        from backend.platform.reports.model import c4_canonical_bytes

        return c4_canonical_bytes(type(self).model_validate(self))


class ReportArtifactDescriptor(FrozenReportModel):
    reference: ArtifactReference
    manifest: ReportArtifactManifest

    @model_validator(mode="after")
    def exact(self) -> Self:
        import hashlib

        from backend.platform.delivery.contracts import OutputDigests

        m, r = self.manifest, self.reference
        if (
            any(
                getattr(m, name) != getattr(r, name)
                for name in (
                    "scope",
                    "binding",
                    "input_fingerprint",
                    "resource_id",
                    "generation_id",
                    "artifact_id",
                    "candidate_id",
                )
            )
            or r.digests
            != OutputDigests(
                content=hashlib.sha256(m.to_bytes()).hexdigest(),
                spec=m.report_spec_digest,
                layout=None,
            )
            or r.size_bytes != len(m.to_bytes())
        ):
            raise ReportContractError("Report descriptor mismatch")
        return self


# API DTO contracts for M6 consumer fixtures
class ReportSlotStatus(FrozenReportModel):
    status: str
    waiting_on: tuple[str, ...] = ()
    reference: ArtifactReference | None = None
    work: WorkSummary | None = None


class ReportSummary(FrozenReportModel):
    scope: VersionScope
    report_id: UUID
    report_type: Literal["architecture_analysis"] = REPORT_TYPE
    profile: HandlerProfile
    input_fingerprint: Digest
    availability: Literal[
        "NOT_SCHEDULED",
        "WAITING",
        "BUILDING",
        "READY",
        "FAILED",
        "CANCELLED",
        "UNAVAILABLE",
    ]
    readability: Literal[
        "metadata_only", "verified", "unknown", "unavailable", "corrupt"
    ]
    reference: ArtifactReference | None = None
    pdf_size_bytes: NonnegativeInt | None = None
    pdf_sha256: Digest | None = None
    page_count: PositiveInt | None = None
    spec_digest: Digest | None = None
    created_at: AwareDatetime
    accepted_at: AwareDatetime | None = None
    observed_at: AwareDatetime
    work: WorkSummary | None = None
    coverage: ReportCoverage | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def exact_summary(self) -> Self:
        if self.availability == "READY" and self.reference is None:
            raise ReportContractError(
                "READY report requires an exact accepted reference"
            )
        if self.reference is not None:
            r = self.reference
            if (
                r.scope != self.scope
                or r.binding != self.profile
                or r.resource_id != self.report_id
                or r.input_fingerprint != self.input_fingerprint
                or r.digests.spec != self.spec_digest
            ):
                raise ReportContractError("report summary reference mismatch")
        return self

    @field_validator("created_at", "accepted_at", "observed_at")
    @classmethod
    def utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value.astimezone(UTC)


class ReportCollection(FrozenReportModel):
    scope: VersionScope
    automatic: ReportSlotStatus
    items: tuple[ReportSummary, ...]
    next_cursor: str | None = None


class ReportGenerationSummary(FrozenReportModel):
    generation_id: UUID
    artifact_id: UUID
    accepted_at: AwareDatetime
    page_count: PositiveInt
    pdf_size_bytes: NonnegativeInt
    pdf_sha256: Digest
    report_spec_digest: Digest
    reference: ArtifactReference

    @field_validator("accepted_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class ReportGenerationPage(FrozenReportModel):
    scope: VersionScope
    report_id: UUID
    items: tuple[ReportGenerationSummary, ...]
    next_cursor: str | None = None


class ReportReadPort(Protocol):
    """Port for reading published report specifications and PDF handles."""

    def read_exact(
        self, scope: VersionScope, reference: ArtifactReference
    ) -> tuple[ReportSpec, ReportArtifactManifest]: ...

    def open_exact(
        self,
        scope: VersionScope,
        reference: ArtifactReference,
        member: Literal["spec", "pdf"] = "pdf",
    ) -> VerifiedArtifactHandle: ...
