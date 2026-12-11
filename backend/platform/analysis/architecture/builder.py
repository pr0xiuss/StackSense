"""Evidence-backed Architecture Model construction from frozen F3."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from backend.platform.analysis.architecture.identity import (
    IdentityResolutionService,
    map_ir_evidence,
)
from backend.platform.analysis.architecture.model import (
    ArchitectureCompleteness,
    ArchitectureConflict,
    ArchitectureDocument,
    ArchitectureEntity,
    ArchitectureEntityKind,
    ArchitectureEvidence,
    ArchitectureFactStatus,
    ArchitectureIdentityConflict,
    ArchitectureRelationship,
    ArchitectureRelationshipKind,
    ArchitectureUnresolvedReason,
    ArchitectureUnresolvedRelationship,
    ResolvedArchitectureInput,
    ValidatedArchitectureModel,
    build_relationship_logical_id,
    encode_identity_component,
    semantic_signature,
)
from backend.platform.analysis.architecture.validator import ArchitectureValidator
from backend.platform.analysis.ir.model import (
    IRConflict,
    IRDocument,
    IREntity,
    IREvidence,
    IRFactStatus,
    IRRelationshipKind,
    IRUnresolvedReason,
)

_RELATIONSHIP_RULES = {
    IRRelationshipKind.CONTAINS: (
        ArchitectureRelationshipKind.CONTAINS,
        "m4.relationship.contains.v1",
    ),
    IRRelationshipKind.DECLARES: (
        ArchitectureRelationshipKind.CONTAINS,
        "m4.relationship.declares_contains.v1",
    ),
    IRRelationshipKind.IMPORTS: (
        ArchitectureRelationshipKind.IMPORTS,
        "m4.relationship.static_import.v1",
    ),
    IRRelationshipKind.STATIC_CALL_REFERENCE: (
        ArchitectureRelationshipKind.CALLS,
        "m4.relationship.static_call.v1",
    ),
    IRRelationshipKind.INHERITS: (
        ArchitectureRelationshipKind.EXTENDS,
        "m4.relationship.static_inheritance.v1",
    ),
    IRRelationshipKind.SOURCE_REFERENCES_DEPENDENCY: (
        ArchitectureRelationshipKind.DEPENDS_ON,
        "m4.relationship.source_dependency.v1",
    ),
    IRRelationshipKind.COMPOSES: (
        ArchitectureRelationshipKind.DEPENDS_ON,
        "m4.relationship.static_composition.v1",
    ),
    IRRelationshipKind.DECLARES_ROUTE: (
        ArchitectureRelationshipKind.CONTAINS,
        "m4.relationship.declares_route.v1",
    ),
}

_UNRESOLVED_REASON_MAP = {
    IRUnresolvedReason.NOT_FOUND: ArchitectureUnresolvedReason.NOT_FOUND,
    IRUnresolvedReason.AMBIGUOUS: ArchitectureUnresolvedReason.AMBIGUOUS,
    IRUnresolvedReason.DYNAMIC: ArchitectureUnresolvedReason.DYNAMIC,
    IRUnresolvedReason.UNSUPPORTED: ArchitectureUnresolvedReason.UNSUPPORTED,
    IRUnresolvedReason.INCOMPLETE_INPUT: ArchitectureUnresolvedReason.INCOMPLETE_INPUT,
}


class ArchitectureBuilder:
    """Construct and validate one canonical in-memory Architecture Model."""

    def __init__(
        self,
        validator: ArchitectureValidator,
        resolver: IdentityResolutionService | None = None,
    ) -> None:
        self._validator = validator
        self._resolver = resolver or IdentityResolutionService()

    def build(
        self, document: IRDocument, architecture_version_id: UUID
    ) -> ValidatedArchitectureModel:
        resolved = self._resolver.resolve(document)
        model = self.construct_candidate(document, resolved, architecture_version_id)
        return self._validator.validate(model)

    def construct_candidate(
        self,
        document: IRDocument,
        resolved: ResolvedArchitectureInput,
        architecture_version_id: UUID,
    ) -> ArchitectureDocument:
        """Construct an unvalidated candidate from the immutable M4 handoff.

        Stage orchestration deliberately separates durable candidate reservation
        from validation/publication.  The caller must validate the returned
        document before it can be published.
        """
        if resolved.analysis_id != document.analysis_id:
            raise ValueError("resolved architecture input does not match F3 analysis")
        return self._construct(document, resolved, architecture_version_id)

    def validate(self, document: ArchitectureDocument) -> ValidatedArchitectureModel:
        """Validate a constructed candidate through the configured validator."""
        return self._validator.validate(document)

    def _construct(
        self,
        source: IRDocument,
        resolved: ResolvedArchitectureInput,
        architecture_version_id: UUID,
    ) -> ArchitectureDocument:
        ir_to_entities = _index_entities_by_ir_key(resolved.entities)
        entities_by_id = {item.logical_id: item for item in resolved.entities}
        source_entities_by_key = {item.ir_key: item for item in source.entities}
        source_evidence = {item.evidence_key: item for item in source.evidence}
        persistence_write_paths = {
            item.path
            for item in source.evidence
            if item.source_record_type == "manifest_fact"
            and item.metadata.get("manifest_type") == "persistence_operation"
            and item.metadata.get("name") == "write"
        }
        evidence = {item.logical_id: item for item in resolved.evidence}
        descriptor_index = _DescriptorIdentityIndex.build(resolved.entities)
        relationships: list[ArchitectureRelationship] = []
        unresolved_relationships: list[ArchitectureUnresolvedRelationship] = []
        unresolved_by_key = {
            item.unresolved_key: item for item in source.unresolved_references
        }

        for item in source.relationships:
            rule = _RELATIONSHIP_RULES.get(item.kind)
            source_logical_id = _single_identity(ir_to_entities, item.source_key)
            if rule is None or source_logical_id is None:
                continue
            kind, rule_id = rule
            if (
                kind == ArchitectureRelationshipKind.CALLS
                and entities_by_id[source_logical_id].kind
                == ArchitectureEntityKind.MODULE
            ):
                kind = ArchitectureRelationshipKind.DEPENDS_ON
                rule_id = "m4.relationship.module_static_reference.v1"
            if item.target_key is not None:
                target_logical_id = _single_identity(ir_to_entities, item.target_key)
                if target_logical_id is None:
                    target = source_entities_by_key.get(item.target_key)
                    if not _preserve_unpromoted_relationship(
                        item.kind,
                        entities_by_id[source_logical_id],
                        target,
                    ):
                        # Low-level IR containment may intentionally terminate at
                        # a symbol that is not architecturally promoted. The same
                        # applies to static source facts that do not establish an
                        # architectural target.
                        continue
                    mapped_evidence = _map_evidence_ids(
                        source.snapshot_id,
                        source_evidence,
                        item.evidence_keys,
                        evidence,
                    )
                    unresolved_relationships.append(
                        _unresolved_relationship(
                            source,
                            kind=kind,
                            source_logical_id=source_logical_id,
                            target_descriptor=_entity_descriptor(
                                target, item.target_key
                            ),
                            reason=ArchitectureUnresolvedReason.UNSUPPORTED,
                            status=ArchitectureFactStatus.UNRESOLVED,
                            evidence_ids=mapped_evidence,
                            source_ir_keys=(item.ir_key,),
                            candidate_references=(item.target_key,),
                            rule_id=f"{rule_id}.unpromoted_target",
                        )
                    )
                    continue
                if source_logical_id == target_logical_id:
                    continue
                mapped_evidence = _map_evidence_ids(
                    source.snapshot_id,
                    source_evidence,
                    item.evidence_keys,
                    evidence,
                )
                src_entity = entities_by_id[source_logical_id]
                tgt_entity = entities_by_id[target_logical_id]
                rel_meta: dict[str, Any] = dict(item.metadata)
                if (
                    tgt_entity.kind == ArchitectureEntityKind.DATABASE
                    and src_entity.kind
                    in {
                        ArchitectureEntityKind.SERVICE,
                        ArchitectureEntityKind.COMPONENT,
                        ArchitectureEntityKind.DATA_REPOSITORY,
                    }
                    and any(
                        evidence[eid].path in persistence_write_paths
                        for eid in src_entity.evidence_ids
                        if eid in evidence
                    )
                ):
                    rel_meta["persistence_action"] = "write"
                kind, rule_id = _relationship_kind_for_target(
                    kind,
                    rule_id,
                    src_entity,
                    tgt_entity,
                    rel_meta,
                )
                relationships.append(
                    _relationship(
                        source,
                        kind=kind,
                        source_logical_id=source_logical_id,
                        target_logical_id=target_logical_id,
                        status=_status(item.status),
                        evidence_ids=mapped_evidence,
                        source_ir_keys=(item.ir_key,),
                        rule_id=rule_id,
                    )
                )
            elif item.unresolved_reference_key is not None:
                unresolved = unresolved_by_key[item.unresolved_reference_key]
                target_logical_id = _resolve_descriptor_identity(
                    unresolved.target_name,
                    source_entity=entities_by_id[source_logical_id],
                    index=descriptor_index,
                )
                if target_logical_id is not None:
                    if source_logical_id != target_logical_id:
                        mapped_evidence = _map_evidence_ids(
                            source.snapshot_id,
                            source_evidence,
                            tuple(
                                sorted(
                                    set(item.evidence_keys + unresolved.evidence_keys)
                                )
                            ),
                            evidence,
                        )
                        src_entity = entities_by_id[source_logical_id]
                        tgt_entity = entities_by_id[target_logical_id]
                        rel_meta = dict(item.metadata)
                        if (
                            tgt_entity.kind == ArchitectureEntityKind.DATABASE
                            and src_entity.kind
                            in {
                                ArchitectureEntityKind.SERVICE,
                                ArchitectureEntityKind.COMPONENT,
                                ArchitectureEntityKind.DATA_REPOSITORY,
                            }
                            and any(
                                evidence[eid].path in persistence_write_paths
                                for eid in src_entity.evidence_ids
                                if eid in evidence
                            )
                        ):
                            rel_meta["persistence_action"] = "write"
                        resolved_kind, resolved_rule_id = _relationship_kind_for_target(
                            kind,
                            rule_id,
                            src_entity,
                            tgt_entity,
                            rel_meta,
                        )
                        relationships.append(
                            _relationship(
                                source,
                                kind=resolved_kind,
                                source_logical_id=source_logical_id,
                                target_logical_id=target_logical_id,
                                status=ArchitectureFactStatus.INFERRED,
                                evidence_ids=mapped_evidence,
                                source_ir_keys=(item.ir_key, unresolved.unresolved_key),
                                rule_id=(
                                    f"{resolved_rule_id}.exact_cross_file_resolution"
                                ),
                            )
                        )
                    continue
                if not _preserve_unresolved_relationship(
                    item.kind,
                    entities_by_id[source_logical_id],
                    unresolved.target_name,
                ):
                    continue
                mapped_evidence = _map_evidence_ids(
                    source.snapshot_id,
                    source_evidence,
                    tuple(sorted(set(item.evidence_keys + unresolved.evidence_keys))),
                    evidence,
                )
                unresolved_relationships.append(
                    _unresolved_relationship(
                        source,
                        kind=kind,
                        source_logical_id=source_logical_id,
                        target_descriptor=unresolved.target_name,
                        reason=_UNRESOLVED_REASON_MAP[unresolved.reason],
                        status=_status(item.status),
                        evidence_ids=mapped_evidence,
                        source_ir_keys=(item.ir_key, unresolved.unresolved_key),
                        candidate_references=unresolved.candidate_references,
                        rule_id=rule_id,
                    )
                )

        relationships.extend(_scope_relationships(source, resolved.entities, evidence))
        relationships.extend(
            _route_handler_relationships(source, resolved.entities, descriptor_index)
        )
        relationships.extend(
            _cross_application_relationships(
                source, resolved.entities, evidence, source_evidence
            )
        )
        merged_relationships = _merge_relationships(relationships)
        merged_unresolved = _merge_unresolved(unresolved_relationships)
        conflicts = [_identity_conflict(source, item) for item in resolved.conflicts]
        conflicts.extend(
            _source_conflict(source, item, source_evidence, evidence)
            for item in source.conflicts
        )

        completeness = ArchitectureCompleteness(
            total_inventory_artifacts=source.completeness.total_inventory_artifacts,
            analyzed_artifacts=source.completeness.analyzed_artifacts,
            failed_artifacts=source.completeness.failed_artifacts,
            total_syntax_documents=source.completeness.total_syntax_documents,
            total_syntax_facts=source.completeness.total_syntax_facts,
            source_entities=len(source.entities),
            source_relationships=len(source.relationships),
            source_unresolved_references=len(source.unresolved_references),
            source_conflicts=len(source.conflicts),
            architecture_entities=len(resolved.entities),
            architecture_relationships=len(merged_relationships),
            architecture_unresolved_relationships=len(merged_unresolved),
            architecture_conflicts=len(conflicts),
            is_partial=source.completeness.is_partial,
        )
        return ArchitectureDocument(
            architecture_version_id=architecture_version_id,
            analysis_id=source.analysis_id,
            project_id=source.project_id,
            repository_id=source.repository_id,
            snapshot_id=source.snapshot_id,
            configuration_fingerprint=source.configuration_fingerprint,
            analyzer_version=source.analyzer_version,
            ir_schema_version=source.ir_schema_version,
            architecture_schema_version=resolved.architecture_schema_version,
            entities=resolved.entities,
            relationships=tuple(merged_relationships),
            evidence=tuple(evidence.values()),
            unresolved_relationships=tuple(merged_unresolved),
            conflicts=tuple(conflicts),
            completeness=completeness,
            source_diagnostic_ids=source.diagnostic_ids,
        )


class ArchitectureFoundationBuilder:
    """Batch 1 compatibility facade for identity-only consumers."""

    def __init__(self, resolver: IdentityResolutionService | None = None) -> None:
        self._resolver = resolver or IdentityResolutionService()

    def resolve_foundation(self, document: IRDocument) -> ResolvedArchitectureInput:
        return self._resolver.resolve(document)


def _index_entities_by_ir_key(
    entities: tuple[ArchitectureEntity, ...],
) -> dict[str, tuple[str, ...]]:
    values: dict[str, list[str]] = defaultdict(list)
    for entity in entities:
        for source_key in entity.source_ir_keys:
            values[source_key].append(entity.logical_id)
    return {key: tuple(sorted(set(ids))) for key, ids in values.items()}


def _single_identity(index: dict[str, tuple[str, ...]], ir_key: str) -> str | None:
    values = index.get(ir_key, ())
    return values[0] if len(values) == 1 else None


def _entity_descriptor(entity: IREntity | None, fallback: str) -> str:
    if entity is None:
        return fallback
    return entity.qualified_name or entity.name


@dataclass(frozen=True)
class _DescriptorIdentityIndex:
    dependencies: tuple[ArchitectureEntity, ...]
    source_boundaries: dict[str, tuple[str, ...]]

    @classmethod
    def build(
        cls, entities: tuple[ArchitectureEntity, ...]
    ) -> _DescriptorIdentityIndex:
        boundaries: dict[str, list[str]] = defaultdict(list)
        dependencies: list[ArchitectureEntity] = []
        for entity in entities:
            if isinstance(entity.metadata.get("dependency_name"), str):
                dependencies.append(entity)
            qualified_name = entity.metadata.get("qualified_name")
            if entity.kind in {
                ArchitectureEntityKind.MODULE,
                ArchitectureEntityKind.CONTROLLER,
                ArchitectureEntityKind.SERVICE,
                ArchitectureEntityKind.DATA_REPOSITORY,
                ArchitectureEntityKind.WORKER,
            } and isinstance(qualified_name, str):
                boundaries[qualified_name].append(entity.logical_id)
        return cls(
            dependencies=tuple(dependencies),
            source_boundaries={
                path: tuple(sorted(ids)) for path, ids in boundaries.items()
            },
        )


def _resolve_descriptor_identity(
    descriptor: str,
    *,
    source_entity: ArchitectureEntity,
    index: _DescriptorIdentityIndex,
) -> str | None:
    """Resolve one static import descriptor to an exact module/dependency entity."""
    dependency_matches = [
        entity.logical_id
        for entity in index.dependencies
        if isinstance(entity.metadata.get("dependency_name"), str)
        and _dependency_matches_descriptor(
            str(entity.metadata["dependency_name"]), descriptor
        )
        and entity.metadata.get("application_namespace")
        == source_entity.metadata.get("application_namespace")
    ]
    if len(dependency_matches) == 1:
        return dependency_matches[0]

    source_path = source_entity.metadata.get("qualified_name")
    candidates = _module_path_candidates(
        descriptor,
        source_path if isinstance(source_path, str) else None,
    )
    exact = {
        logical_id
        for path, logical_ids in index.source_boundaries.items()
        if _module_path_matches(path, candidates)
        for logical_id in logical_ids
    }
    return next(iter(exact)) if len(exact) == 1 else None


def _dependency_matches_descriptor(dependency_name: str, descriptor: str) -> bool:
    if dependency_name.startswith("@"):
        descriptor_root = "/".join(descriptor.split("/")[:2])
    else:
        descriptor_root = descriptor.split("/", maxsplit=1)[0].split(".", maxsplit=1)[0]
    return descriptor_root == dependency_name


def _module_path_candidates(
    descriptor: str, source_path: str | None
) -> tuple[str, ...]:
    normalized = descriptor.replace("\\", "/")
    bases: set[str] = set()
    if normalized.startswith(".") and source_path is not None:
        parent = PurePosixPath(source_path).parent
        parts: list[str] = list(parent.parts)
        for part in PurePosixPath(normalized).parts:
            if part in {"", "."}:
                continue
            if part == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(part)
        bases.add("/".join(parts))
    else:
        dotted = normalized.lstrip(".").replace(".", "/")
        if dotted:
            bases.add(dotted)
    return tuple(sorted(bases))


def _module_path_matches(path: str, candidates: tuple[str, ...]) -> bool:
    normalized_path = path.replace("\\", "/")
    without_extension = _without_source_extension(normalized_path)
    for candidate in candidates:
        normalized_candidate = _without_source_extension(candidate)
        if without_extension == normalized_candidate or without_extension.endswith(
            f"/{normalized_candidate}"
        ):
            return True
        if (
            without_extension.endswith("/index")
            and without_extension[:-6] == normalized_candidate
        ):
            return True
        if without_extension.endswith("/__init__") and without_extension[:-9].endswith(
            normalized_candidate
        ):
            return True
    return False


def _without_source_extension(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".py"}:
        return path[: -len(suffix)]
    return path


def _preserve_unpromoted_relationship(
    kind: IRRelationshipKind,
    source: ArchitectureEntity,
    target: IREntity | None,
) -> bool:
    """Keep only unresolved records that still describe architecture.

    F3 intentionally contains source-level declarations and references.  An
    unpromoted function, hook, DOM method, or local variable is not thereby an
    unresolved Architecture Model entity.  Backend architectural roles remain
    useful diagnostics when their statically referenced target was not promoted.
    """
    if kind in {IRRelationshipKind.CONTAINS, IRRelationshipKind.DECLARES}:
        return False
    return (
        target is not None
        and kind
        in {
            IRRelationshipKind.STATIC_CALL_REFERENCE,
            IRRelationshipKind.SOURCE_REFERENCES_DEPENDENCY,
            IRRelationshipKind.INHERITS,
        }
        and _is_backend_architectural_source(source)
    )


def _preserve_unresolved_relationship(
    kind: IRRelationshipKind,
    source: ArchitectureEntity,
    target_descriptor: str,
) -> bool:
    if kind == IRRelationshipKind.IMPORTS:
        # Relative source imports represent repository-internal module edges.
        # Styles/assets and bare runtime/library imports remain available in F3
        # but are not missing Architecture Model entities.
        suffix = PurePosixPath(target_descriptor).suffix.lower()
        return target_descriptor.startswith(".") and suffix not in {
            ".css",
            ".scss",
            ".sass",
            ".less",
            ".svg",
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
        }
    if kind in {
        IRRelationshipKind.STATIC_CALL_REFERENCE,
        IRRelationshipKind.INHERITS,
        IRRelationshipKind.SOURCE_REFERENCES_DEPENDENCY,
    }:
        return _is_backend_architectural_source(source)
    return False


def _is_backend_architectural_source(entity: ArchitectureEntity) -> bool:
    if entity.metadata.get("architectural_role") == "frontend_component":
        return False
    return entity.kind in {
        ArchitectureEntityKind.SERVICE,
        ArchitectureEntityKind.CONTROLLER,
        ArchitectureEntityKind.WORKER,
        ArchitectureEntityKind.DATA_REPOSITORY,
        ArchitectureEntityKind.COMPONENT,
    }


def _relationship_kind_for_target(
    kind: ArchitectureRelationshipKind,
    rule_id: str,
    source: ArchitectureEntity,
    target: ArchitectureEntity,
    metadata: Mapping[str, Any],
) -> tuple[ArchitectureRelationshipKind, str]:
    if kind == ArchitectureRelationshipKind.CALLS and target.kind in {
        ArchitectureEntityKind.LIBRARY,
        ArchitectureEntityKind.CONFIGURATION_COMPONENT,
    }:
        return (
            ArchitectureRelationshipKind.DEPENDS_ON,
            f"{rule_id}.static_library_dependency",
        )
    if (
        kind == ArchitectureRelationshipKind.CALLS
        and source.kind
        in {
            ArchitectureEntityKind.SERVICE,
            ArchitectureEntityKind.COMPONENT,
            ArchitectureEntityKind.DATA_REPOSITORY,
        }
        and target.kind == ArchitectureEntityKind.DATABASE
        and metadata.get("persistence_action") == "write"
    ):
        return (
            ArchitectureRelationshipKind.PERSISTS_TO,
            f"{rule_id}.explicit_persistence_write",
        )
    if kind == ArchitectureRelationshipKind.CALLS and target.kind not in {
        ArchitectureEntityKind.SERVICE,
        ArchitectureEntityKind.MODULE,
        ArchitectureEntityKind.COMPONENT,
        ArchitectureEntityKind.CONTROLLER,
        ArchitectureEntityKind.DATA_REPOSITORY,
        ArchitectureEntityKind.ENDPOINT,
        ArchitectureEntityKind.EXTERNAL_API,
        ArchitectureEntityKind.DATABASE,
    }:
        return (
            ArchitectureRelationshipKind.DEPENDS_ON,
            f"{rule_id}.static_dependency",
        )
    if kind == ArchitectureRelationshipKind.IMPORTS and target.kind not in {
        ArchitectureEntityKind.MODULE,
        ArchitectureEntityKind.COMPONENT,
        ArchitectureEntityKind.LIBRARY,
    }:
        return (
            ArchitectureRelationshipKind.DEPENDS_ON,
            f"{rule_id}.static_infrastructure_dependency",
        )
    if (
        kind == ArchitectureRelationshipKind.IMPORTS
        and target.kind == ArchitectureEntityKind.MODULE
        and source.kind
        in {
            ArchitectureEntityKind.CONTROLLER,
            ArchitectureEntityKind.SERVICE,
            ArchitectureEntityKind.WORKER,
            ArchitectureEntityKind.DATA_REPOSITORY,
            ArchitectureEntityKind.COMPONENT,
        }
        and source.metadata.get("application_namespace") is not None
        and source.metadata.get("application_namespace")
        == target.metadata.get("application_namespace")
    ):
        return (
            ArchitectureRelationshipKind.DEPENDS_ON,
            f"{rule_id}.internal_component_dependency",
        )
    if kind == ArchitectureRelationshipKind.DEPENDS_ON:
        resolved = _dependency_relationship_kind(source, target, metadata)
        suffix = (
            "explicit_persistence_write"
            if resolved == ArchitectureRelationshipKind.PERSISTS_TO
            else resolved.value
        )
        return resolved, f"{rule_id}.{suffix}"
    return kind, rule_id


def _dependency_relationship_kind(
    source: ArchitectureEntity,
    target: ArchitectureEntity,
    metadata: Mapping[str, Any],
) -> ArchitectureRelationshipKind:
    if (
        target.kind == ArchitectureEntityKind.DATABASE
        and source.kind
        in {
            ArchitectureEntityKind.SERVICE,
            ArchitectureEntityKind.COMPONENT,
            ArchitectureEntityKind.DATA_REPOSITORY,
        }
        and metadata.get("persistence_action") == "write"
    ):
        return ArchitectureRelationshipKind.PERSISTS_TO
    if target.kind in {
        ArchitectureEntityKind.EXTERNAL_SERVICE,
        ArchitectureEntityKind.EXTERNAL_API,
        ArchitectureEntityKind.MESSAGE_BROKER,
    }:
        return ArchitectureRelationshipKind.CONNECTS_TO
    if target.kind in {
        ArchitectureEntityKind.LIBRARY,
        ArchitectureEntityKind.CONFIGURATION_COMPONENT,
    }:
        return ArchitectureRelationshipKind.USES
    if target.kind in {ArchitectureEntityKind.QUEUE, ArchitectureEntityKind.TOPIC}:
        action = metadata.get("messaging_action")
        if action == "consume":
            return ArchitectureRelationshipKind.CONSUMES
        if action == "produce":
            return ArchitectureRelationshipKind.PRODUCES
    return ArchitectureRelationshipKind.DEPENDS_ON


def _map_evidence_ids(
    snapshot_id: UUID,
    source: dict[str, IREvidence],
    source_keys: tuple[str, ...],
    output: dict[str, ArchitectureEvidence],
) -> tuple[str, ...]:
    mapped_ids: list[str] = []
    for key in source_keys:
        mapped = map_ir_evidence(snapshot_id, source[key])
        output[mapped.logical_id] = mapped
        mapped_ids.append(mapped.logical_id)
    return tuple(mapped_ids)


def _relationship(
    document: IRDocument,
    *,
    kind: ArchitectureRelationshipKind,
    source_logical_id: str,
    target_logical_id: str,
    status: ArchitectureFactStatus,
    evidence_ids: tuple[str, ...],
    source_ir_keys: tuple[str, ...],
    rule_id: str,
) -> ArchitectureRelationship:
    return ArchitectureRelationship(
        logical_id=build_relationship_logical_id(
            project_id=document.project_id,
            repository_id=document.repository_id,
            kind=kind,
            source_logical_id=source_logical_id,
            target_logical_id=target_logical_id,
        ),
        kind=kind,
        source_logical_id=source_logical_id,
        target_logical_id=target_logical_id,
        status=status,
        evidence_ids=evidence_ids,
        source_ir_keys=source_ir_keys,
        metadata={"transformation_rule_ids": (rule_id,)},
    )


def _unresolved_relationship(
    document: IRDocument,
    *,
    kind: ArchitectureRelationshipKind,
    source_logical_id: str,
    target_descriptor: str,
    reason: ArchitectureUnresolvedReason,
    status: ArchitectureFactStatus,
    evidence_ids: tuple[str, ...],
    source_ir_keys: tuple[str, ...],
    candidate_references: tuple[str, ...],
    rule_id: str,
) -> ArchitectureUnresolvedRelationship:
    return ArchitectureUnresolvedRelationship(
        logical_id=build_relationship_logical_id(
            project_id=document.project_id,
            repository_id=document.repository_id,
            kind=kind,
            source_logical_id=source_logical_id,
            target_logical_id=None,
            unresolved_descriptor=target_descriptor,
        ),
        kind=kind,
        source_logical_id=source_logical_id,
        target_descriptor=target_descriptor,
        reason=reason,
        status=status,
        evidence_ids=evidence_ids,
        source_ir_keys=source_ir_keys,
        candidate_references=candidate_references,
        metadata={"transformation_rule_ids": (rule_id,)},
    )


def _scope_relationships(
    document: IRDocument,
    entities: tuple[ArchitectureEntity, ...],
    evidence: dict[str, ArchitectureEvidence],
) -> list[ArchitectureRelationship]:
    applications: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    for entity in entities:
        scope = entity.metadata.get("application_namespace")
        if isinstance(scope, str) and entity.kind in {
            ArchitectureEntityKind.APPLICATION,
            ArchitectureEntityKind.FRONTEND_APPLICATION,
        }:
            applications[scope].append(entity)
    if not applications:
        return []
    persistence_write_paths: set[str] = set()
    persistence_write_evidence_by_path: dict[str, list[str]] = defaultdict(list)
    for ev in document.evidence:
        if (
            ev.source_record_type == "manifest_fact"
            and ev.metadata.get("manifest_type") == "persistence_operation"
            and ev.metadata.get("name") == "write"
        ):
            persistence_write_paths.add(ev.path)
            persistence_write_evidence_by_path[ev.path].append(
                map_ir_evidence(document.snapshot_id, ev).logical_id
            )
    persistence_writers_by_scope: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    if persistence_write_paths:
        # Index DATA_REPOSITORY/SERVICE/COMPONENT entities by stem for imports
        repo_paths_by_scope_stem: dict[tuple[str, str], set[str]] = defaultdict(set)
        for ent in entities:
            ent_scope = ent.metadata.get("application_namespace")
            if not isinstance(ent_scope, str) or ent.kind not in {
                ArchitectureEntityKind.DATA_REPOSITORY,
                ArchitectureEntityKind.SERVICE,
                ArchitectureEntityKind.COMPONENT,
            }:
                continue
            for eid in ent.evidence_ids:
                arch_ev = evidence.get(eid)
                if arch_ev is None:
                    continue
                if arch_ev.path in persistence_write_paths:
                    persistence_writers_by_scope[ent_scope][arch_ev.path].update(
                        persistence_write_evidence_by_path[arch_ev.path]
                    )
                stem = PurePosixPath(arch_ev.path).with_suffix("").as_posix()
                repo_paths_by_scope_stem[(ent_scope, stem)].add(arch_ev.path)
        for ev in document.evidence:
            if (
                ev.source_record_type != "import_fact"
                or ev.path not in persistence_write_paths
            ):
                continue
            src_mod = str(ev.metadata.get("source_module") or "")
            if not src_mod.startswith("."):
                continue
            from posixpath import normpath as _posix_normpath

            parent = PurePosixPath(ev.path).parent
            joined = PurePosixPath(
                _posix_normpath(f"{parent.as_posix()}/{src_mod}")
                if parent.as_posix() != "."
                else src_mod
            )
            stem = joined.with_suffix("").as_posix().lstrip("./")
            for (ent_scope, ent_stem), ent_paths in repo_paths_by_scope_stem.items():
                if ent_stem == stem:
                    for ep in ent_paths:
                        persistence_writers_by_scope[ent_scope][ep].update(
                            persistence_write_evidence_by_path[ev.path]
                        )
    engines_by_path: dict[str, set[str]] = defaultdict(set)
    for ev in document.evidence:
        if ev.source_record_type == "import_fact":
            mod = str(ev.metadata.get("source_module") or "").casefold()
            if mod == "sqlalchemy" or mod.startswith("sqlalchemy."):
                engines_by_path[ev.path].add("sql")
            elif any(
                mod == tok or mod.startswith(f"{tok}.") or mod.startswith(f"{tok}/")
                for tok in (
                    "psycopg",
                    "psycopg2",
                    "asyncpg",
                    "pg",
                    "@prisma/client",
                    "prisma",
                )
            ):
                engines_by_path[ev.path].add("postgresql")
            elif any(
                mod == tok or mod.startswith(f"{tok}.") or mod.startswith(f"{tok}/")
                for tok in ("pymongo", "motor", "mongoose", "mongodb")
            ):
                engines_by_path[ev.path].add("mongodb")
            elif mod == "neo4j" or mod.startswith("neo4j."):
                engines_by_path[ev.path].add("neo4j")
            elif "elasticsearch" in mod.split(".") or any(
                mod == tok or mod.startswith(f"{tok}.") or mod.startswith(f"{tok}/")
                for tok in ("elasticsearch", "@elastic/elasticsearch")
            ):
                engines_by_path[ev.path].add("elasticsearch")
        elif ev.source_record_type == "manifest_fact":
            mtype = ev.metadata.get("manifest_type")
            if mtype in {
                "sqlalchemy_database_configuration",
                "sqlalchemy_settings_reference",
                "postgres_database_configuration",
            }:
                engines_by_path[ev.path].add("postgresql")
            elif mtype == "mongodb_database_configuration":
                engines_by_path[ev.path].add("mongodb")
            elif mtype == "neo4j_database_configuration":
                engines_by_path[ev.path].add("neo4j")
            elif mtype == "elasticsearch_database_configuration":
                engines_by_path[ev.path].add("elasticsearch")

    db_counts_by_scope_tech: dict[tuple[str, str], int] = defaultdict(int)
    for ent in entities:
        if ent.kind != ArchitectureEntityKind.DATABASE:
            continue
        tech = ent.metadata.get("infrastructure_technology")
        if not isinstance(tech, str) or not tech:
            continue
        raw_scopes = ent.metadata.get("application_namespaces")
        if isinstance(raw_scopes, (list, tuple)) and raw_scopes:
            ent_scopes = [s for s in raw_scopes if isinstance(s, str)]
        else:
            single_scope = ent.metadata.get("application_namespace")
            ent_scopes = [single_scope] if isinstance(single_scope, str) else []
        for sc in ent_scopes:
            db_counts_by_scope_tech[(sc, tech)] += 1

    output: list[ArchitectureRelationship] = []
    workers_by_path: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    for worker in entities:
        if worker.kind == ArchitectureEntityKind.WORKER:
            for path in {
                evidence[key].path for key in worker.evidence_ids if key in evidence
            }:
                workers_by_path[path].append(worker)
    actors_by_path: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    for actor in entities:
        if actor.kind in {
            ArchitectureEntityKind.WORKER,
            ArchitectureEntityKind.SERVICE,
            ArchitectureEntityKind.COMPONENT,
        }:
            qname = actor.metadata.get("qualified_name")
            if isinstance(qname, str) and qname:
                actors_by_path[qname].append(actor)

    for entity in entities:
        if entity.kind in {
            ArchitectureEntityKind.APPLICATION,
            ArchitectureEntityKind.FRONTEND_APPLICATION,
        }:
            continue
        if (
            entity.kind == ArchitectureEntityKind.QUEUE
            and entity.metadata.get("promotion_rule_id")
            == "m4.infrastructure.celery_task_queue.v1"
        ):
            broker_id = entity.metadata.get("broker_logical_id")
            if isinstance(broker_id, str) and broker_id:
                output.append(
                    _relationship(
                        document,
                        kind=ArchitectureRelationshipKind.DEPENDS_ON,
                        source_logical_id=entity.logical_id,
                        target_logical_id=broker_id,
                        status=ArchitectureFactStatus.INFERRED,
                        evidence_ids=entity.evidence_ids,
                        source_ir_keys=entity.source_ir_keys,
                        rule_id="m4.relationship.celery_queue_broker.v1",
                    )
                )
            for prod_path in entity.metadata.get("producer_paths") or ():
                for prod_actor in actors_by_path.get(prod_path, ()):
                    output.append(
                        _relationship(
                            document,
                            kind=ArchitectureRelationshipKind.PRODUCES,
                            source_logical_id=prod_actor.logical_id,
                            target_logical_id=entity.logical_id,
                            status=ArchitectureFactStatus.INFERRED,
                            evidence_ids=tuple(
                                sorted(
                                    set(prod_actor.evidence_ids)
                                    | set(entity.evidence_ids)
                                )
                            ),
                            source_ir_keys=(),
                            rule_id="m4.relationship.celery_task_producer.v1",
                        )
                    )
            for cons_path in entity.metadata.get("consumer_paths") or ():
                for cons_actor in actors_by_path.get(cons_path, ()):
                    output.append(
                        _relationship(
                            document,
                            kind=ArchitectureRelationshipKind.CONSUMES,
                            source_logical_id=cons_actor.logical_id,
                            target_logical_id=entity.logical_id,
                            status=ArchitectureFactStatus.INFERRED,
                            evidence_ids=tuple(
                                sorted(
                                    set(cons_actor.evidence_ids)
                                    | set(entity.evidence_ids)
                                )
                            ),
                            source_ir_keys=(),
                            rule_id="m4.relationship.celery_task_consumer.v1",
                        )
                    )
            continue
        worker_bindings = entity.metadata.get("celery_worker_bindings")
        if entity.kind in {
            ArchitectureEntityKind.MESSAGE_BROKER,
            ArchitectureEntityKind.DATABASE,
        } and (
            worker_bindings
            or entity.metadata.get("promotion_rule_id")
            in {
                "m4.infrastructure.celery_broker_configuration.v1",
                "m4.infrastructure.celery_settings_default.v1",
            }
        ):
            by_binding = entity.metadata.get("evidence_ids_by_binding") or {}
            bindings_to_check: list[tuple[str, str, tuple[str, ...]]] = []
            if isinstance(worker_bindings, (list, tuple)) and worker_bindings:
                for pair in worker_bindings:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        b_scope, b_path = pair[0], pair[1]
                        if isinstance(b_scope, str) and isinstance(b_path, str):
                            ev_ids = tuple(
                                by_binding.get(
                                    f"{b_scope}::{b_path}", entity.evidence_ids
                                )
                            )
                            bindings_to_check.append((b_scope, b_path, ev_ids))
            else:
                scope = entity.metadata.get("application_namespace")
                if isinstance(scope, str) and len(applications.get(scope, ())) == 1:
                    paths = {
                        evidence[key].path
                        for key in entity.evidence_ids
                        if key in evidence
                    }
                    caller_path = entity.metadata.get("caller_path")
                    if isinstance(caller_path, str):
                        paths &= {caller_path}
                    for path in sorted(paths):
                        bindings_to_check.append((scope, path, entity.evidence_ids))
            for b_scope, b_path, ev_ids in bindings_to_check:
                if len(applications.get(b_scope, ())) != 1:
                    continue
                matching_workers = {
                    item.logical_id: item
                    for item in workers_by_path.get(b_path, ())
                    if item.metadata.get("application_namespace") == b_scope
                }
                if len(matching_workers) == 1:
                    worker = next(iter(matching_workers.values()))
                    output.append(
                        _relationship(
                            document,
                            kind=ArchitectureRelationshipKind.DEPENDS_ON,
                            source_logical_id=worker.logical_id,
                            target_logical_id=entity.logical_id,
                            status=ArchitectureFactStatus.INFERRED,
                            evidence_ids=tuple(
                                sorted(set(ev_ids) | set(worker.evidence_ids))
                            ),
                            source_ir_keys=worker.source_ir_keys,
                            rule_id="m4.relationship.celery_broker_configuration.v1",
                        )
                    )
            continue

        if entity.kind == ArchitectureEntityKind.DATABASE and (
            entity.metadata.get("evidence_basis") == "application_configured"
            or entity.metadata.get("identity_basis")
            == "configuration_to_deployment_match"
            or (
                entity.metadata.get("promotion_rule_id")
                == "m4.database.manifest_and_source_usage.v1"
                and entity.metadata.get("client_reference_evidence") is True
            )
        ):
            raw_scopes = entity.metadata.get("application_namespaces")
            if isinstance(raw_scopes, (list, tuple)) and raw_scopes:
                target_scopes = [s for s in raw_scopes if isinstance(s, str)]
            else:
                single_scope = entity.metadata.get("application_namespace")
                target_scopes = [single_scope] if isinstance(single_scope, str) else []
            ev_by_scope = entity.metadata.get("evidence_ids_by_scope") or {}
            for sc in target_scopes:
                owners = applications.get(sc, ())
                if len(owners) != 1:
                    continue
                owner = owners[0]
                scoped_ev_ids = tuple(ev_by_scope.get(sc, entity.evidence_ids))
                # Static dependency evidence, not an observed runtime connection.
                output.append(
                    _relationship(
                        document,
                        kind=ArchitectureRelationshipKind.DEPENDS_ON,
                        source_logical_id=owner.logical_id,
                        target_logical_id=entity.logical_id,
                        status=ArchitectureFactStatus.INFERRED,
                        evidence_ids=scoped_ev_ids,
                        source_ir_keys=entity.source_ir_keys,
                        rule_id="m4.relationship.application_database_evidence.v1",
                    )
                )
                scoped_db_paths = {
                    evidence[eid].path for eid in scoped_ev_ids if eid in evidence
                }
                writer_paths = persistence_writers_by_scope.get(sc, {})
                tech = entity.metadata.get("infrastructure_technology")
                is_unique_in_scope = (
                    isinstance(tech, str)
                    and db_counts_by_scope_tech.get((sc, tech), 0) == 1
                    and entity.metadata.get("identity_resolution_status") != "ambiguous"
                    and entity.status != ArchitectureFactStatus.CONFLICTING
                )
                matching_engines: set[str] = set()
                if isinstance(tech, str):
                    matching_engines.add(tech)
                    if tech in {"postgresql", "mysql", "sqlite"}:
                        matching_engines.add("sql")
                if writer_paths and (scoped_db_paths or is_unique_in_scope):
                    for writer in entities:
                        if (
                            writer.kind
                            not in {
                                ArchitectureEntityKind.DATA_REPOSITORY,
                                ArchitectureEntityKind.SERVICE,
                                ArchitectureEntityKind.COMPONENT,
                            }
                            or writer.metadata.get("application_namespace") != sc
                        ):
                            continue
                        w_paths = {
                            evidence[eid].path
                            for eid in writer.evidence_ids
                            if eid in evidence
                        }
                        matched_paths = w_paths & scoped_db_paths & writer_paths.keys()
                        if not matched_paths and is_unique_in_scope:
                            matched_paths = {
                                wp
                                for wp in (w_paths & writer_paths.keys())
                                if engines_by_path.get(wp, set()) & matching_engines
                            }
                        if not matched_paths:
                            continue
                        write_ev_ids = tuple(
                            sorted(
                                {
                                    *scoped_ev_ids,
                                    *(
                                        eid
                                        for mp in matched_paths
                                        for eid in writer_paths[mp]
                                        if eid in evidence
                                    ),
                                }
                            )
                        )
                        output.append(
                            _relationship(
                                document,
                                kind=ArchitectureRelationshipKind.PERSISTS_TO,
                                source_logical_id=writer.logical_id,
                                target_logical_id=entity.logical_id,
                                status=ArchitectureFactStatus.INFERRED,
                                evidence_ids=write_ev_ids,
                                source_ir_keys=entity.source_ir_keys,
                                rule_id="m4.relationship.explicit_persistence_write",
                            )
                        )
            continue

        scope = entity.metadata.get("application_namespace")
        owners = applications.get(scope, ()) if isinstance(scope, str) else ()
        if len(owners) != 1:
            continue
        owner = owners[0]
        if entity.kind == ArchitectureEntityKind.ENDPOINT:
            kind = ArchitectureRelationshipKind.EXPOSES
        elif entity.kind in {
            ArchitectureEntityKind.SERVICE,
            ArchitectureEntityKind.MODULE,
            ArchitectureEntityKind.COMPONENT,
            ArchitectureEntityKind.CONTROLLER,
            ArchitectureEntityKind.WORKER,
            ArchitectureEntityKind.DATA_REPOSITORY,
        }:
            kind = ArchitectureRelationshipKind.CONTAINS
        else:
            continue
        output.append(
            _relationship(
                document,
                kind=kind,
                source_logical_id=owner.logical_id,
                target_logical_id=entity.logical_id,
                status=entity.status,
                evidence_ids=entity.evidence_ids,
                source_ir_keys=entity.source_ir_keys,
                rule_id=(
                    "m4.relationship.application_exposes_endpoint.v1"
                    if kind == ArchitectureRelationshipKind.EXPOSES
                    else "m4.relationship.application_contains_scoped_entity.v1"
                ),
            )
        )
        for evidence_id in entity.evidence_ids:
            if evidence_id not in evidence:
                raise KeyError(f"missing scoped entity evidence: {evidence_id}")
    return output


def _normalize_api_route(path: str) -> tuple[str, ...]:
    cleaned = path.strip().split("?", 1)[0].split("#", 1)[0].strip("/")
    if not cleaned:
        return ()
    parts: list[str] = []
    for seg in cleaned.split("/"):
        if (seg.startswith("{") and seg.endswith("}")) or seg.startswith(":"):
            parts.append("{p}")
        else:
            parts.append(seg.lower())
    return tuple(parts)


def _route_matches(call_segs: tuple[str, ...], endpoint_segs: tuple[str, ...]) -> bool:
    if not call_segs or not endpoint_segs:
        return False
    # Avoid trivial 1-segment root matches like /api against everything.
    if len(call_segs) < 2 and len(endpoint_segs) < 2:
        return call_segs == endpoint_segs
    if len(call_segs) == len(endpoint_segs):
        return all(
            a == b or a == "{p}" or b == "{p}"
            for a, b in zip(call_segs, endpoint_segs, strict=True)
        )
    # Allow a call to a collection/resource prefix (e.g. /api/v1/projects)
    # to match endpoints under it (/api/v1/projects/{p}).
    if len(call_segs) >= 2 and len(call_segs) < len(endpoint_segs):
        return all(
            a == b or a == "{p}" or b == "{p}"
            for a, b in zip(call_segs, endpoint_segs[: len(call_segs)], strict=True)
        )
    # Or a longer client path (/api/v1/analyses/{p}/events) matching a mounted
    # router prefix (/api/v1/analyses).
    if len(endpoint_segs) >= 2 and len(endpoint_segs) < len(call_segs):
        return all(
            a == b or a == "{p}" or b == "{p}"
            for a, b in zip(call_segs[: len(endpoint_segs)], endpoint_segs, strict=True)
        )
    return False


def _cross_application_relationships(
    document: IRDocument,
    entities: tuple[ArchitectureEntity, ...],
    evidence: dict[str, ArchitectureEvidence],
    source_evidence: dict[str, IREvidence],
) -> list[ArchitectureRelationship]:
    """Emit inferred cross-application DEPENDS_ON from HTTP client evidence."""
    from backend.platform.analysis.architecture.identity import map_ir_evidence

    apps_by_scope: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    scopes_by_path: dict[str, set[str]] = defaultdict(set)
    endpoints_by_scope: dict[str, list[tuple[tuple[str, ...], ArchitectureEntity]]] = (
        defaultdict(list)
    )

    for entity in entities:
        scope = entity.metadata.get("application_namespace")
        if not isinstance(scope, str):
            continue
        if entity.kind in {
            ArchitectureEntityKind.APPLICATION,
            ArchitectureEntityKind.FRONTEND_APPLICATION,
        }:
            apps_by_scope[scope].append(entity)
        elif entity.kind == ArchitectureEntityKind.ENDPOINT:
            raw_path = entity.metadata.get("path")
            if isinstance(raw_path, str):
                segs = _normalize_api_route(raw_path)
                if segs:
                    endpoints_by_scope[scope].append((segs, entity))
        for eid in entity.evidence_ids:
            ev = evidence.get(eid)
            if ev is not None:
                scopes_by_path[ev.path].add(scope)

    unique_apps = {
        sc: items[0] for sc, items in apps_by_scope.items() if len(items) == 1
    }
    if len(unique_apps) < 2:
        return []

    calls_by_scope: dict[str, list[tuple[ArchitectureEvidence, IREvidence]]] = (
        defaultdict(list)
    )
    base_paths_by_scope: dict[str, set[str]] = defaultdict(set)
    route_prefixes_by_scope: dict[str, set[str]] = defaultdict(set)
    for ir_ev in sorted(source_evidence.values(), key=lambda item: item.evidence_key):
        if ir_ev.source_record_type != "manifest_fact":
            continue
        mtype = ir_ev.metadata.get("manifest_type")
        if mtype == "api_route_prefix":
            owners = scopes_by_path.get(ir_ev.path, set())
            if len(owners) == 1:
                owner_scope = next(iter(owners))
                raw_prefix = ir_ev.metadata.get("name")
                if isinstance(raw_prefix, str) and raw_prefix.startswith("/"):
                    route_prefixes_by_scope[owner_scope].add(raw_prefix.rstrip("/"))
            continue
        if mtype != "http_client_call":
            continue
        lower_path = ir_ev.path.lower()
        if any(
            tok in lower_path
            for tok in ("/tests/", "/test/", "/__tests__/", ".test.", ".spec.")
        ):
            continue
        owners = scopes_by_path.get(ir_ev.path, set())
        if len(owners) != 1:
            continue
        owner_scope = next(iter(owners))
        if owner_scope not in unique_apps:
            continue
        mapped_ev = map_ir_evidence(document.snapshot_id, ir_ev)
        calls_by_scope[owner_scope].append((mapped_ev, ir_ev))
        if ir_ev.metadata.get("scope") == "url_template" and (
            ir_ev.metadata.get("version")
            or str(ir_ev.metadata.get("name", "")).startswith("/api/")
        ):
            raw_base = ir_ev.metadata.get("name")
            if isinstance(raw_base, str) and raw_base.startswith("/"):
                base_paths_by_scope[owner_scope].add(raw_base.rstrip("/"))

    output: list[ArchitectureRelationship] = []
    for src_scope in sorted(calls_by_scope):
        src_app = unique_apps[src_scope]
        client_evs = calls_by_scope[src_scope]
        base_paths = base_paths_by_scope.get(src_scope, set())
        scores: list[tuple[int, str, set[str], dict[str, ArchitectureEvidence]]] = []
        for tgt_scope, tgt_app in sorted(unique_apps.items()):
            if (
                tgt_scope == src_scope
                or tgt_app.kind != ArchitectureEntityKind.APPLICATION
            ):
                continue
            tgt_endpoints = endpoints_by_scope.get(tgt_scope, ())
            if not tgt_endpoints:
                continue
            tgt_prefixes = sorted(
                route_prefixes_by_scope.get(tgt_scope, ()),
                key=lambda p: (-len(p), p),
            )
            matched_call_ids: set[str] = set()
            matched_ev_ids: set[str] = set()
            new_ev_map: dict[str, ArchitectureEvidence] = {}
            prefix_bonus = 0
            for ev, _ in client_evs:
                raw_call = ev.metadata.get("name")
                if not isinstance(raw_call, str):
                    continue
                candidate_paths = [raw_call]
                for bp in sorted(base_paths):
                    if bp and not raw_call.startswith(bp):
                        candidate_paths.append(f"{bp}{raw_call}")
                # Strip mounted router prefixes owned by tgt_scope
                # (e.g. /api/v1, /analyses).
                expanded_cands: list[tuple[str, bool]] = [
                    (c, False) for c in candidate_paths
                ]
                for c in candidate_paths:
                    cur = c
                    stripped_any = False
                    for _ in range(2):
                        matched_pref = next(
                            (p for p in tgt_prefixes if cur.startswith(f"{p}/")),
                            None,
                        )
                        if matched_pref is None:
                            break
                        cur = cur[len(matched_pref) :]
                        stripped_any = True
                        if len(cur) >= 2:
                            expanded_cands.append((cur, True))
                    if (
                        stripped_any
                        and len(cur) >= 2
                        and (cur, True) not in expanded_cands
                    ):
                        expanded_cands.append((cur, True))
                for cand, used_prefix in expanded_cands:
                    c_segs = _normalize_api_route(cand)
                    hits = [
                        ep
                        for ep_segs, ep in tgt_endpoints
                        if _route_matches(c_segs, ep_segs)
                    ]
                    if hits:
                        matched_call_ids.add(ev.logical_id)
                        matched_ev_ids.add(ev.logical_id)
                        new_ev_map[ev.logical_id] = ev
                        if used_prefix:
                            prefix_bonus += 1
                        for ep in hits:
                            matched_ev_ids.update(ep.evidence_ids)
                        break
            if matched_call_ids:
                scores.append(
                    (
                        len(matched_call_ids) + prefix_bonus,
                        tgt_scope,
                        matched_ev_ids,
                        new_ev_map,
                    )
                )
        if not scores:
            continue
        scores.sort(key=lambda item: (-item[0], item[1]))
        top_score, winner_scope, winner_evs, winner_new_ev = scores[0]
        if len(scores) > 1 and scores[1][0] == top_score:
            # Ambiguous tie across multiple backend applications: fail closed.
            continue
        for eid, ev_obj in winner_new_ev.items():
            evidence.setdefault(eid, ev_obj)
        output.append(
            _relationship(
                document,
                kind=ArchitectureRelationshipKind.DEPENDS_ON,
                source_logical_id=src_app.logical_id,
                target_logical_id=unique_apps[winner_scope].logical_id,
                status=ArchitectureFactStatus.INFERRED,
                evidence_ids=tuple(sorted(winner_evs)),
                source_ir_keys=(),
                rule_id="m4.relationship.cross_application_client_evidence.v1",
            )
        )
    return output


def _route_handler_relationships(
    document: IRDocument,
    entities: tuple[ArchitectureEntity, ...],
    descriptor_index: _DescriptorIdentityIndex,
) -> list[ArchitectureRelationship]:
    endpoints = tuple(
        entity for entity in entities if entity.kind == ArchitectureEntityKind.ENDPOINT
    )
    if not endpoints:
        return []
    architecture_by_id = {entity.logical_id: entity for entity in entities}
    architecture_by_ir_key = _index_entities_by_ir_key(entities)
    source_by_ir_key = {entity.ir_key: entity for entity in document.entities}
    unresolved_by_key = {
        item.unresolved_key: item for item in document.unresolved_references
    }
    handlers: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    controllers_by_path: dict[str, list[ArchitectureEntity]] = defaultdict(list)
    for entity in entities:
        qualified = entity.metadata.get("qualified_name")
        if isinstance(qualified, str):
            handlers[qualified].append(entity)
            if entity.kind == ArchitectureEntityKind.CONTROLLER:
                controllers_by_path[_qualified_source_path(qualified)].append(entity)
    output: list[ArchitectureRelationship] = []
    for endpoint in endpoints:
        handler = endpoint.metadata.get("handler")
        matches: tuple[ArchitectureEntity, ...] = (
            tuple(handlers.get(handler, ())) if isinstance(handler, str) else ()
        )
        rule_id = "m4.relationship.endpoint_routes_to_exact_handler.v1"
        status = ArchitectureFactStatus.CONFIRMED
        if len(matches) != 1 and isinstance(handler, str):
            matches = tuple(
                controllers_by_path.get(_qualified_source_path(handler), ())
            )
            rule_id = "m4.relationship.endpoint_routes_to_source_controller.v1"
            status = ArchitectureFactStatus.INFERRED
        if len(matches) != 1 and endpoint.source_ir_keys:
            source_endpoint = source_by_ir_key.get(endpoint.source_ir_keys[0])
            module_key = (
                source_endpoint.module_key if source_endpoint is not None else None
            )
            module_logical_id = (
                _single_identity(architecture_by_ir_key, module_key)
                if module_key is not None
                else None
            )
            module_entity = (
                architecture_by_id.get(module_logical_id)
                if module_logical_id is not None
                else None
            )
            imported_controllers: dict[str, ArchitectureEntity] = {}
            if module_key is not None and module_entity is not None:
                for relationship in document.relationships:
                    if (
                        relationship.kind != IRRelationshipKind.IMPORTS
                        or relationship.source_key != module_key
                        or relationship.unresolved_reference_key is None
                    ):
                        continue
                    unresolved = unresolved_by_key.get(
                        relationship.unresolved_reference_key
                    )
                    if unresolved is None:
                        continue
                    target_id = _resolve_descriptor_identity(
                        unresolved.target_name,
                        source_entity=module_entity,
                        index=descriptor_index,
                    )
                    target = architecture_by_id.get(target_id) if target_id else None
                    if (
                        target is not None
                        and target.kind == ArchitectureEntityKind.CONTROLLER
                    ):
                        imported_controllers[target.logical_id] = target
            matches = tuple(imported_controllers.values())
            rule_id = "m4.relationship.endpoint_routes_to_imported_controller.v1"
            status = ArchitectureFactStatus.INFERRED
        if len(matches) != 1:
            continue
        output.append(
            _relationship(
                document,
                kind=ArchitectureRelationshipKind.ROUTES_TO,
                source_logical_id=endpoint.logical_id,
                target_logical_id=matches[0].logical_id,
                status=status,
                evidence_ids=tuple(
                    sorted(set(endpoint.evidence_ids + matches[0].evidence_ids))
                ),
                source_ir_keys=tuple(
                    sorted(set(endpoint.source_ir_keys + matches[0].source_ir_keys))
                ),
                rule_id=rule_id,
            )
        )
    return output


def _qualified_source_path(qualified_name: str) -> str:
    return qualified_name.split("::", maxsplit=1)[0].replace("\\", "/")


def _merge_relationships(
    relationships: list[ArchitectureRelationship],
) -> list[ArchitectureRelationship]:
    groups: dict[str, list[ArchitectureRelationship]] = defaultdict(list)
    for relationship in relationships:
        groups[relationship.logical_id].append(relationship)
    merged: list[ArchitectureRelationship] = []
    for logical_id in sorted(groups):
        group = groups[logical_id]
        first = sorted(group, key=lambda item: item.source_ir_keys)[0]
        merged.append(
            replace(
                first,
                status=_merged_status([item.status for item in group]),
                evidence_ids=tuple(
                    evidence for item in group for evidence in item.evidence_ids
                ),
                source_ir_keys=tuple(
                    source_key for item in group for source_key in item.source_ir_keys
                ),
                metadata={
                    "transformation_rule_ids": tuple(
                        sorted(
                            {
                                rule_id
                                for item in group
                                for rule_id in item.metadata.get(
                                    "transformation_rule_ids", ()
                                )
                                if isinstance(rule_id, str)
                            }
                        )
                    )
                },
            )
        )
    return merged


def _merge_unresolved(
    relationships: list[ArchitectureUnresolvedRelationship],
) -> list[ArchitectureUnresolvedRelationship]:
    groups: dict[str, list[ArchitectureUnresolvedRelationship]] = defaultdict(list)
    for relationship in relationships:
        groups[relationship.logical_id].append(relationship)
    output: list[ArchitectureUnresolvedRelationship] = []
    for logical_id in sorted(groups):
        group = groups[logical_id]
        first = sorted(group, key=lambda item: item.source_ir_keys)[0]
        output.append(
            replace(
                first,
                status=_merged_status([item.status for item in group]),
                evidence_ids=tuple(
                    evidence for item in group for evidence in item.evidence_ids
                ),
                source_ir_keys=tuple(
                    source_key for item in group for source_key in item.source_ir_keys
                ),
                candidate_references=tuple(
                    candidate
                    for item in group
                    for candidate in item.candidate_references
                ),
                metadata={
                    "transformation_rule_ids": tuple(
                        sorted(
                            {
                                rule_id
                                for item in group
                                for rule_id in item.metadata.get(
                                    "transformation_rule_ids", ()
                                )
                                if isinstance(rule_id, str)
                            }
                        )
                    )
                },
            )
        )
    return output


def _identity_conflict(
    document: IRDocument, source: ArchitectureIdentityConflict
) -> ArchitectureConflict:
    signature = semantic_signature(
        {
            "type": "identity_collision",
            "subject": source.logical_id,
            "signatures": source.semantic_signatures,
        }
    )
    return ArchitectureConflict(
        logical_id=f"conflict://snapshot/{str(document.snapshot_id).lower()}/{signature}",
        conflict_type="identity_collision",
        subject_key=source.logical_id,
        evidence_ids=source.evidence_ids,
        details={
            "semantic_signatures": source.semantic_signatures,
            "source_ir_keys": source.source_ir_keys,
            "reason": source.reason,
        },
    )


def _source_conflict(
    document: IRDocument,
    source: IRConflict,
    source_evidence: dict[str, IREvidence],
    evidence: dict[str, ArchitectureEvidence],
) -> ArchitectureConflict:
    mapped = _map_evidence_ids(
        document.snapshot_id,
        source_evidence,
        source.competing_evidence_keys,
        evidence,
    )
    return ArchitectureConflict(
        logical_id=(
            f"conflict://snapshot/{str(document.snapshot_id).lower()}/"
            f"{encode_identity_component(source.conflict_key)}"
        ),
        conflict_type=source.conflict_type,
        subject_key=source.subject_key,
        evidence_ids=mapped,
        details=source.details,
    )


def _status(status: IRFactStatus) -> ArchitectureFactStatus:
    return ArchitectureFactStatus(status.value)


def _merged_status(statuses: list[ArchitectureFactStatus]) -> ArchitectureFactStatus:
    values = set(statuses)
    if ArchitectureFactStatus.CONFLICTING in values:
        return ArchitectureFactStatus.CONFLICTING
    if ArchitectureFactStatus.UNRESOLVED in values:
        return ArchitectureFactStatus.UNRESOLVED
    if len(statuses) > 1:
        return ArchitectureFactStatus.SUPPORTED
    return statuses[0]


__all__ = ["ArchitectureBuilder", "ArchitectureFoundationBuilder"]
