"""Deterministic M4 identity resolution over frozen F3 documents."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from posixpath import normpath
from typing import Any, Protocol
from uuid import UUID

from backend.platform.analysis.architecture.model import (
    ArchitectureEntity,
    ArchitectureEntityKind,
    ArchitectureEvidence,
    ArchitectureEvidencePolarity,
    ArchitectureEvidenceStrength,
    ArchitectureFactStatus,
    ArchitectureIdentityCollisionError,
    ArchitectureIdentityConflict,
    ArchitectureModelError,
    ResolvedArchitectureInput,
    build_entity_logical_id,
    build_evidence_logical_id,
    normalize_route_path,
    semantic_signature,
)
from backend.platform.analysis.domain.constants import ARCHITECTURE_SCHEMA_VERSION
from backend.platform.analysis.ir.model import (
    IRDocument,
    IREntity,
    IREntityKind,
    IREvidence,
    IRFactStatus,
    IRRelationshipKind,
)


@dataclass(frozen=True)
class HistoricalIdentityRecord:
    logical_id: str
    semantic_signature: str
    kind: ArchitectureEntityKind


class HistoricalIdentityReader(Protocol):
    def list_latest_identities(
        self, project_id: UUID, repository_id: UUID
    ) -> tuple[HistoricalIdentityRecord, ...]: ...


@dataclass(frozen=True)
class PromotionDecision:
    kind: ArchitectureEntityKind
    namespace_parts: tuple[str, ...]
    anchor_parts: tuple[str, ...]
    name: str
    status: ArchitectureFactStatus
    rule_id: str
    metadata: dict[str, Any]


class InitialPromotionRuleTable:
    """Conservative Batch 1 rules; Batch 2 completes relationship semantics."""

    def decide(
        self,
        entity: IREntity,
        *,
        default_application_scope: str | None = None,
        resolved_framework: str | None = None,
    ) -> PromotionDecision | None:
        if not entity.evidence_keys:
            return None
        metadata = dict(entity.metadata)

        if entity.kind == IREntityKind.DATABASE:
            engine = metadata.get("database_engine")
            scope = metadata.get("application_namespace")
            if not isinstance(engine, str) or not isinstance(scope, str):
                return None
            if metadata.get("usage_evidence") is not True:
                return None
            return PromotionDecision(
                kind=ArchitectureEntityKind.DATABASE,
                namespace_parts=("database", scope),
                anchor_parts=(engine,),
                name=entity.name,
                status=_status(entity),
                rule_id="m4.database.configured_usage.v1",
                metadata={
                    "application_namespace": scope,
                    "database_engine": engine,
                },
            )

        if entity.kind == IREntityKind.EXTERNAL_SYSTEM:
            system_type = metadata.get("external_kind")
            anchor = metadata.get("identity_anchor")
            scope = metadata.get("application_namespace")
            if not isinstance(anchor, str) or not isinstance(scope, str):
                return None
            if metadata.get("usage_evidence") is not True:
                return None
            external_kind = {
                "service": ArchitectureEntityKind.EXTERNAL_SERVICE,
                "api": ArchitectureEntityKind.EXTERNAL_API,
            }.get(
                system_type if isinstance(system_type, str) else "",
                ArchitectureEntityKind.UNKNOWN,
            )
            unresolved_reason = metadata.get("unresolved_reason")
            if external_kind == ArchitectureEntityKind.UNKNOWN and not isinstance(
                unresolved_reason, str
            ):
                return None
            return PromotionDecision(
                kind=external_kind,
                namespace_parts=("external", scope),
                anchor_parts=(anchor,),
                name=entity.name,
                status=_status(entity),
                rule_id=f"m4.external.{external_kind.value}.configured_usage.v1",
                metadata={
                    "application_namespace": scope,
                    "external_kind": system_type or "unknown",
                    "unresolved_reason": unresolved_reason,
                },
            )

        if entity.kind == IREntityKind.MESSAGE_INFRASTRUCTURE:
            infrastructure_type = metadata.get("infrastructure_kind")
            anchor = metadata.get("identity_anchor")
            scope = metadata.get("application_namespace")
            message_kind = {
                "broker": ArchitectureEntityKind.MESSAGE_BROKER,
                "queue": ArchitectureEntityKind.QUEUE,
                "topic": ArchitectureEntityKind.TOPIC,
            }.get(infrastructure_type if isinstance(infrastructure_type, str) else "")
            if (
                message_kind is None
                or not isinstance(anchor, str)
                or not isinstance(scope, str)
            ):
                return None
            if metadata.get("usage_evidence") is not True:
                return None
            return PromotionDecision(
                kind=message_kind,
                namespace_parts=("messaging", scope),
                anchor_parts=(anchor,),
                name=entity.name,
                status=_status(entity),
                rule_id=f"m4.messaging.{message_kind.value}.configured_usage.v1",
                metadata={
                    "application_namespace": scope,
                    "infrastructure_kind": infrastructure_type,
                },
            )

        if entity.kind == IREntityKind.CONFIGURATION:
            anchor = metadata.get("identity_anchor")
            scope = metadata.get("application_namespace")
            if metadata.get("architecture_effect") is not True:
                return None
            if not isinstance(anchor, str) or not isinstance(scope, str):
                return None
            return PromotionDecision(
                kind=ArchitectureEntityKind.CONFIGURATION_COMPONENT,
                namespace_parts=("configuration", scope),
                anchor_parts=(anchor,),
                name=entity.name,
                status=_status(entity),
                rule_id="m4.configuration.architecture_effect.v1",
                metadata={"application_namespace": scope},
            )

        if entity.kind == IREntityKind.APPLICATION:
            boundary = metadata.get("runtime_role") or metadata.get("entry_point")
            if not isinstance(boundary, str) or not entity.evidence_keys:
                return None
            kind = (
                ArchitectureEntityKind.FRONTEND_APPLICATION
                if boundary.lower() in {"browser", "client", "frontend"}
                else ArchitectureEntityKind.APPLICATION
            )
            return PromotionDecision(
                kind=kind,
                namespace_parts=("application",),
                anchor_parts=(entity.qualified_name or entity.name, boundary),
                name=entity.name,
                status=_status(entity),
                rule_id="m4.application.explicit_boundary.v1",
                metadata={
                    "runtime_role": boundary,
                    "application_namespace": metadata.get(
                        "application_namespace", entity.qualified_name or entity.name
                    ),
                },
            )

        if entity.kind == IREntityKind.MODULE:
            if not entity.qualified_name:
                return None
            if entity.language not in {
                "python",
                "javascript",
                "typescript",
                "jsx",
                "tsx",
            }:
                return None
            if metadata.get("declaration_kind") in {"module", "package"}:
                return None
            scope = metadata.get("application_namespace")
            if not isinstance(scope, str):
                scope = default_application_scope
            if not isinstance(scope, str):
                if metadata.get("shared_boundary") is not True:
                    return None
                scope = "shared"
            return PromotionDecision(
                kind=ArchitectureEntityKind.MODULE,
                namespace_parts=("application", scope),
                anchor_parts=(entity.qualified_name or entity.name,),
                name=entity.name,
                status=_status(entity),
                rule_id="m4.module.scoped_package.v1",
                metadata={
                    "application_namespace": scope,
                    "qualified_name": entity.qualified_name,
                },
            )

        if entity.kind == IREntityKind.COMPONENT:
            if not entity.qualified_name:
                return None
            role = metadata.get("architectural_role")
            framework = entity.framework or resolved_framework
            if not isinstance(role, str) and framework is None:
                return None
            scope = metadata.get("application_namespace")
            if not isinstance(scope, str):
                scope = default_application_scope
            if not isinstance(scope, str):
                return None
            kind = self._component_kind(role)
            if kind == ArchitectureEntityKind.LIBRARY and not (
                metadata.get("manifest_declared") is True
                and metadata.get("source_referenced") is True
            ):
                return None
            return PromotionDecision(
                kind=kind,
                namespace_parts=("application", scope),
                anchor_parts=(entity.qualified_name or entity.name, kind.value),
                name=entity.name,
                status=_status(entity),
                rule_id=(
                    metadata["role_inference_rule_id"]
                    if isinstance(metadata.get("role_inference_rule_id"), str)
                    else "m4.component.structural_role.v1"
                ),
                metadata={
                    "application_namespace": scope,
                    "architectural_role": (
                        role
                        or (
                            "frontend_component"
                            if framework == "react"
                            else "component"
                        )
                    ),
                    "framework": framework,
                    "qualified_name": entity.qualified_name,
                    **(
                        {"role_inference_signals": metadata["role_inference_signals"]}
                        if isinstance(metadata.get("role_inference_signals"), tuple)
                        else {}
                    ),
                },
            )

        if entity.kind == IREntityKind.ENDPOINT:
            # FastAPI routes are decorator declarations. Generic ``.get`` and
            # ``.delete`` calls in a module that imports FastAPI are ordinary
            # source references, not HTTP interfaces.
            if (
                (entity.framework or resolved_framework) == "fastapi"
                and isinstance(metadata.get("reference_kind"), str)
                and metadata.get("reference_kind") != "decorator"
            ):
                return None
            method = metadata.get("method") or metadata.get("http_method")
            path = metadata.get("path") or metadata.get("route_path")
            scope = metadata.get("application_namespace")
            if not isinstance(scope, str):
                scope = default_application_scope
            if not all(isinstance(value, str) for value in (method, path, scope)):
                return None
            if not entity.qualified_name:
                return None
            assert isinstance(method, str) and isinstance(path, str)
            assert isinstance(scope, str)
            method, path = method.upper(), normalize_route_path(path)
            return PromotionDecision(
                kind=ArchitectureEntityKind.ENDPOINT,
                namespace_parts=("application", scope),
                anchor_parts=(method, path),
                name=f"{method} {path}",
                status=_status(entity),
                rule_id="m4.endpoint.explicit_route.v1",
                metadata={
                    "application_namespace": scope,
                    "method": method,
                    "path": path,
                    "handler": entity.qualified_name,
                    "framework": entity.framework or resolved_framework,
                    **{
                        key: metadata[key]
                        for key in ("mount_path", "declared_path")
                        if isinstance(metadata.get(key), str)
                    },
                },
            )
        return None

    @staticmethod
    def _component_kind(role: object) -> ArchitectureEntityKind:
        if isinstance(role, str):
            mapped = {
                "controller": ArchitectureEntityKind.CONTROLLER,
                "worker": ArchitectureEntityKind.WORKER,
                "data_repository": ArchitectureEntityKind.DATA_REPOSITORY,
                "service": ArchitectureEntityKind.SERVICE,
                "library": ArchitectureEntityKind.LIBRARY,
            }.get(role.lower())
            if mapped is not None:
                return mapped
        return ArchitectureEntityKind.COMPONENT


class IdentityResolutionService:
    def __init__(
        self,
        *,
        rules: InitialPromotionRuleTable | None = None,
        history: HistoricalIdentityReader | None = None,
    ) -> None:
        self._rules = rules or InitialPromotionRuleTable()
        self._history = history

    def resolve(self, document: IRDocument) -> ResolvedArchitectureInput:
        evidence_by_key = {item.evidence_key: item for item in document.evidence}
        used_evidence: dict[str, ArchitectureEvidence] = {}
        scope_index = _ApplicationScopeIndex.build(document)
        root_candidates = _root_application_candidates(
            document, evidence_by_key, scope_index
        )
        dependency_candidates = _dependency_candidates(
            document, evidence_by_key, scope_index
        )
        candidates: list[ArchitectureEntity] = [
            *root_candidates,
            *dependency_candidates,
        ]
        evidence_source_by_logical_id = {
            build_evidence_logical_id(document.snapshot_id, source.evidence_key): source
            for source in document.evidence
        }
        mapped_evidence_by_key: dict[str, ArchitectureEvidence] = {}

        def mapped_evidence(source: IREvidence) -> ArchitectureEvidence:
            mapped = mapped_evidence_by_key.get(source.evidence_key)
            if mapped is None:
                mapped = map_ir_evidence(document.snapshot_id, source)
                mapped_evidence_by_key[source.evidence_key] = mapped
            return mapped

        for candidate in candidates:
            for evidence_id in candidate.evidence_ids:
                source_evidence = evidence_source_by_logical_id[evidence_id]
                used_evidence[evidence_id] = mapped_evidence(source_evidence)
        root_scopes = {
            item.metadata["application_namespace"]
            for item in root_candidates
            if isinstance(item.metadata.get("application_namespace"), str)
        }
        default_scope = next(iter(root_scopes)) if len(root_scopes) == 1 else None
        persistence_db_paths = _derive_persistence_db_paths(document, evidence_by_key)
        for source in document.entities:
            effective_source = scope_index.with_resolved_route_path(source)
            explicit_framework = effective_source.framework
            resolved_framework = (
                explicit_framework
                if isinstance(explicit_framework, str)
                else scope_index.framework_for_entity(effective_source, evidence_by_key)
            )
            backend_role = _derive_backend_architectural_role(
                effective_source,
                evidence_by_key,
                resolved_framework=resolved_framework,
                route_paths=scope_index.route_paths,
                persistence_db_paths=persistence_db_paths,
            )
            if backend_role is not None:
                role, rule_id, signals, display_name = backend_role
                effective_source = replace(
                    effective_source,
                    kind=IREntityKind.COMPONENT,
                    name=display_name,
                    status=(
                        effective_source.status
                        if effective_source.status == IRFactStatus.CONFLICTING
                        else IRFactStatus.INFERRED
                    ),
                    metadata={
                        **effective_source.metadata,
                        "architectural_role": role,
                        "role_inference_rule_id": rule_id,
                        "role_inference_signals": signals,
                    },
                )
            explicit_scope = effective_source.metadata.get("application_namespace")
            resolved_scope = (
                explicit_scope
                if isinstance(explicit_scope, str)
                else scope_index.scope_for_entity(effective_source, evidence_by_key)
            )
            decision = self._rules.decide(
                effective_source,
                default_application_scope=resolved_scope or default_scope,
                resolved_framework=resolved_framework,
            )
            if decision is None:
                continue
            missing = set(source.evidence_keys) - evidence_by_key.keys()
            if missing:
                raise ArchitectureModelError(
                    f"candidate {source.ir_key} has missing evidence: {sorted(missing)}"
                )
            semantic: dict[str, Any] = {
                "kind": decision.kind.value,
                "namespace": decision.namespace_parts,
                "anchor": decision.anchor_parts,
            }
            discriminator = decision.metadata.get("handler")
            if decision.kind == ArchitectureEntityKind.ENDPOINT and isinstance(
                discriminator, str
            ):
                semantic["identity_discriminator"] = discriminator
            signature = semantic_signature(semantic)
            logical_id = build_entity_logical_id(
                project_id=document.project_id,
                repository_id=document.repository_id,
                kind=decision.kind,
                namespace_parts=decision.namespace_parts,
                anchor_parts=decision.anchor_parts,
            )
            evidence_ids: list[str] = []
            has_conflicting_evidence = False
            for key in source.evidence_keys:
                mapped = mapped_evidence(evidence_by_key[key])
                used_evidence[mapped.logical_id] = mapped
                evidence_ids.append(mapped.logical_id)
                has_conflicting_evidence = (
                    has_conflicting_evidence
                    or mapped.polarity == ArchitectureEvidencePolarity.CONFLICTING
                )
            candidates.append(
                ArchitectureEntity(
                    logical_id=logical_id,
                    semantic_signature=signature,
                    kind=decision.kind,
                    name=decision.name,
                    namespace=decision.namespace_parts,
                    status=(
                        ArchitectureFactStatus.CONFLICTING
                        if has_conflicting_evidence
                        else decision.status
                    ),
                    evidence_ids=tuple(evidence_ids),
                    source_ir_keys=(source.ir_key,),
                    metadata={
                        **decision.metadata,
                        "promotion_rule_id": decision.rule_id,
                    },
                )
            )
        existing_actor_qnames = {
            c.metadata.get("qualified_name")
            for c in candidates
            if c.kind
            in {
                ArchitectureEntityKind.WORKER,
                ArchitectureEntityKind.SERVICE,
                ArchitectureEntityKind.COMPONENT,
            }
            and c.metadata.get("promotion_rule_id")
            != "m4.worker.celery_task_consumer.v1"
            and isinstance(c.metadata.get("qualified_name"), str)
        }
        candidates = [
            c
            for c in candidates
            if not (
                c.metadata.get("promotion_rule_id")
                == "m4.worker.celery_task_consumer.v1"
                and c.metadata.get("qualified_name") in existing_actor_qnames
            )
        ]
        referenced_ev_ids = {eid for c in candidates for eid in c.evidence_ids}
        used_evidence = {
            k: v for k, v in used_evidence.items() if k in referenced_ev_ids
        }
        resolved, conflicts = self._merge_and_disambiguate(candidates)
        resolved = self._apply_exact_history(document, resolved)
        return ResolvedArchitectureInput(
            analysis_id=document.analysis_id,
            project_id=document.project_id,
            repository_id=document.repository_id,
            snapshot_id=document.snapshot_id,
            configuration_fingerprint=document.configuration_fingerprint,
            analyzer_version=document.analyzer_version,
            ir_schema_version=document.ir_schema_version,
            architecture_schema_version=ARCHITECTURE_SCHEMA_VERSION,
            entities=tuple(resolved),
            evidence=tuple(used_evidence.values()),
            conflicts=tuple(conflicts),
            source_diagnostic_ids=document.diagnostic_ids,
        )

    def _merge_and_disambiguate(
        self, candidates: list[ArchitectureEntity]
    ) -> tuple[list[ArchitectureEntity], list[ArchitectureIdentityConflict]]:
        groups: dict[str, list[ArchitectureEntity]] = defaultdict(list)
        for candidate in candidates:
            groups[candidate.logical_id].append(candidate)
        output: list[ArchitectureEntity] = []
        conflicts: list[ArchitectureIdentityConflict] = []
        for base_id in sorted(groups):
            by_signature: dict[str, list[ArchitectureEntity]] = defaultdict(list)
            for candidate in groups[base_id]:
                by_signature[candidate.semantic_signature].append(candidate)
            if len(by_signature) == 1:
                output.append(_merge_equivalent(next(iter(by_signature.values()))))
                continue
            signatures = tuple(sorted(by_signature))
            conflicts.append(
                ArchitectureIdentityConflict(
                    logical_id=base_id,
                    semantic_signatures=signatures,
                    source_ir_keys=tuple(
                        key for item in groups[base_id] for key in item.source_ir_keys
                    ),
                    evidence_ids=tuple(
                        key for item in groups[base_id] for key in item.evidence_ids
                    ),
                )
            )
            for signature in signatures:
                merged = _merge_equivalent(by_signature[signature])
                output.append(
                    replace(
                        merged,
                        logical_id=f"{base_id}/disambiguator/sha256-{signature}",
                        status=ArchitectureFactStatus.CONFLICTING,
                    )
                )
        return output, conflicts

    def _apply_exact_history(
        self, document: IRDocument, entities: list[ArchitectureEntity]
    ) -> list[ArchitectureEntity]:
        if self._history is None:
            return entities
        prior = self._history.list_latest_identities(
            document.project_id, document.repository_id
        )
        scope_prefix = (
            f"architecture://project/{str(document.project_id).lower()}"
            f"/repository/{str(document.repository_id).lower()}/"
        )
        prior_groups: dict[tuple[ArchitectureEntityKind, str], set[str]] = defaultdict(
            set
        )
        for item in prior:
            if item.logical_id.startswith(f"{scope_prefix}{item.kind.value}/"):
                prior_groups[(item.kind, item.semantic_signature)].add(item.logical_id)
        ambiguous = [key for key, ids in prior_groups.items() if len(ids) > 1]
        if ambiguous:
            raise ArchitectureIdentityCollisionError(
                "historical identities contain ambiguous exact matches"
            )
        prior_by_signature = {key: next(iter(ids)) for key, ids in prior_groups.items()}
        return [
            replace(
                entity,
                logical_id=prior_by_signature.get(
                    (entity.kind, entity.semantic_signature), entity.logical_id
                ),
            )
            for entity in entities
        ]


def _status(entity: IREntity) -> ArchitectureFactStatus:
    return {
        "confirmed": ArchitectureFactStatus.CONFIRMED,
        "inferred": ArchitectureFactStatus.INFERRED,
        "unresolved": ArchitectureFactStatus.UNRESOLVED,
        "conflicting": ArchitectureFactStatus.CONFLICTING,
    }[entity.status.value]


_BACKEND_FRAMEWORKS = frozenset({"django", "express", "fastapi", "flask", "nestjs"})
_NON_PRODUCTION_PATH_TOKENS = frozenset(
    {
        "test",
        "tests",
        "spec",
        "specs",
        "fixture",
        "fixtures",
        "migration",
        "migrations",
        "frontend",
        "client",
        "components",
        "pages",
        "hooks",
    }
)
_APPLICATION_SCOPE_EXCLUDED_PATH_TOKENS = frozenset(
    {"test", "tests", "spec", "specs", "fixture", "fixtures", "migration", "migrations"}
)
_ROLE_PATH_TOKENS: tuple[tuple[str, frozenset[str]], ...] = (
    (
        "controller",
        frozenset({"controller", "controllers", "views", "viewsets"}),
    ),
    (
        "data_repository",
        frozenset(
            {"repo", "repos", "repository", "repositories", "dao", "dal", "data_access"}
        ),
    ),
    (
        "service",
        frozenset(
            {"service", "services", "usecase", "usecases", "interactor", "interactors"}
        ),
    ),
    (
        "worker",
        frozenset(
            {
                "worker",
                "workers",
                "task",
                "tasks",
                "job",
                "jobs",
                "consumer",
                "consumers",
            }
        ),
    ),
)
_ROLE_NAME_SUFFIXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("controller", ("controller", "view", "viewset")),
    ("data_repository", ("repository", "dao")),
    ("service", ("service", "usecase", "interactor")),
    ("worker", ("worker", "task", "job", "consumer")),
)
_ROUTE_DECORATOR_SUFFIXES = frozenset(
    {"route", "get", "post", "put", "patch", "delete", "options", "head", "websocket"}
)


_DB_CLIENT_IMPORT_TOKENS = frozenset(
    {
        "@prisma/client",
        "prisma",
        "@elastic/elasticsearch",
        "elasticsearch",
        "neo4j",
        "mongoose",
        "sequelize",
        "typeorm",
        "mongodb",
        "pg",
        "mysql",
        "mysql2",
        "sqlalchemy",
        "pymongo",
        "motor",
        "psycopg",
        "psycopg2",
        "asyncpg",
    }
)
_DB_CONFIG_MANIFEST_TYPES = frozenset(
    {
        "elasticsearch_database_configuration",
        "sqlalchemy_database_configuration",
        "sqlalchemy_settings_reference",
        "mongodb_database_configuration",
        "neo4j_database_configuration",
        "postgres_database_configuration",
        "mysql_database_configuration",
    }
)


def _derive_persistence_db_paths(
    document: IRDocument,
    evidence_by_key: dict[str, IREvidence],
) -> frozenset[str]:
    """Identify module paths with evidence-backed DB persistence responsibility."""
    write_paths: set[str] = set()
    db_client_paths: set[str] = set()
    for ev in document.evidence:
        if ev.source_record_type == "manifest_fact":
            mtype = ev.metadata.get("manifest_type")
            if mtype == "persistence_operation" and ev.metadata.get("name") == "write":
                write_paths.add(ev.path)
            elif mtype in _DB_CONFIG_MANIFEST_TYPES:
                db_client_paths.add(ev.path)
        elif ev.source_record_type == "import_fact":
            src_mod = str(ev.metadata.get("source_module") or "").casefold()
            if (
                src_mod in _DB_CLIENT_IMPORT_TOKENS
                or "elasticsearch" in src_mod.split(".")
                or any(
                    src_mod.startswith(f"{tok}/") or src_mod.startswith(f"{tok}.")
                    for tok in _DB_CLIENT_IMPORT_TOKENS
                )
            ):
                db_client_paths.add(ev.path)

    # A module that directly performs database writes and uses a DB client is a
    # data_repository. A module that instantiates/exports a DB client and is
    # imported by a persistence-writing module in the same repo also qualifies.
    result = set(write_paths & db_client_paths)
    if write_paths and db_client_paths:
        module_paths_by_stem: dict[str, set[str]] = defaultdict(set)
        for p in db_client_paths:
            stem = PurePosixPath(p).with_suffix("").as_posix()
            module_paths_by_stem[stem].add(p)
        for ev in document.evidence:
            if ev.source_record_type != "import_fact" or ev.path not in write_paths:
                continue
            src_mod = str(ev.metadata.get("source_module") or "")
            if not src_mod.startswith("."):
                continue
            parent = PurePosixPath(ev.path).parent
            joined = PurePosixPath(
                posixpath_normpath(f"{parent.as_posix()}/{src_mod}")
                if parent.as_posix() != "."
                else src_mod
            )
            stem = joined.with_suffix("").as_posix().lstrip("./")
            for candidate in module_paths_by_stem.get(stem, ()):
                result.add(candidate)
    return frozenset(result)


def posixpath_normpath(value: str) -> str:
    from posixpath import normpath

    return normpath(value)


def _derive_backend_architectural_role(
    entity: IREntity,
    evidence_by_key: dict[str, IREvidence],
    *,
    resolved_framework: str | None,
    route_paths: frozenset[str] = frozenset(),
    persistence_db_paths: frozenset[str] = frozenset(),
) -> tuple[str, str, tuple[str, ...], str] | None:
    """Derive a conservative backend boundary without changing frozen F3.

    Modules in conventional backend boundary directories represent one
    architectural unit per source file. Top-level declarations are promoted
    only when their name or route decorator is explicit. Nested methods and
    ordinary helpers remain source-level F3 symbols.
    """
    if entity.kind not in {IREntityKind.MODULE, IREntityKind.SYMBOL}:
        return None
    if resolved_framework not in _BACKEND_FRAMEWORKS:
        return None
    if entity.metadata.get("declaration_kind") in {"module", "package"}:
        return None
    if entity.kind == IREntityKind.SYMBOL and entity.container_key is not None:
        return None

    paths = _entity_source_paths(entity, evidence_by_key)
    if not paths:
        return None
    path = paths[0]
    path_tokens = set(_identifier_tokens(path))
    if path_tokens & _NON_PRODUCTION_PATH_TOKENS:
        return None

    signals: list[str] = [f"framework:{resolved_framework}"]
    role: str | None = None
    rule_id: str | None = None

    path_role = _role_from_boundary_path(path)
    if entity.kind == IREntityKind.MODULE:
        if path_role is not None:
            role, token = path_role
            signals.append(f"path_token:{token}")
            rule_id = "m4.component.backend_path_role.v1"
        elif path in route_paths:
            role = "controller"
            signals.append("framework_route_module")
            rule_id = "m4.component.backend_route_module.v1"
        elif path in persistence_db_paths:
            role = "data_repository"
            signals.append("persistence_evidence")
            rule_id = "m4.component.backend_persistence_role.v1"
    else:
        # The module is the boundary when its file/directory already declares
        # a role; do not duplicate it as one entity per class or function.
        if path_role is not None or path in route_paths:
            return None
        if entity.metadata.get("declaration_kind") == "class":
            name = entity.name.casefold()
            for candidate_role, suffixes in _ROLE_NAME_SUFFIXES:
                if any(name.endswith(suffix) for suffix in suffixes):
                    role = candidate_role
                    signals.append(f"name_suffix:{candidate_role}")
                    rule_id = "m4.component.backend_named_role.v1"
                    break
        if role is None and entity.metadata.get("declaration_kind") in {
            "function",
            "method",
        }:
            decorators = entity.metadata.get("decorators", ())
            if isinstance(decorators, tuple):
                route_decorators = sorted(
                    decorator
                    for decorator in decorators
                    if isinstance(decorator, str)
                    and decorator.casefold().rsplit(".", maxsplit=1)[-1]
                    in _ROUTE_DECORATOR_SUFFIXES
                )
                if route_decorators:
                    role = "controller"
                    signals.append(f"route_decorator:{route_decorators[0]}")
                    rule_id = "m4.component.backend_route_handler.v1"

    if role is None or rule_id is None:
        return None
    display_name = (
        _architectural_boundary_name(path, role)
        if entity.kind == IREntityKind.MODULE
        else entity.name
    )
    return role, rule_id, tuple(sorted(signals)), display_name


def _identifier_tokens(value: str) -> tuple[str, ...]:
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    return tuple(
        token.casefold() for token in re.split(r"[^A-Za-z0-9]+", expanded) if token
    )


def _role_from_boundary_path(path: str) -> tuple[str, str] | None:
    source = PurePosixPath(path)
    # Prefer the most specific suffix in the filename, then the immediate
    # directory. A distant ancestor named "repositories" or "services" is a
    # domain boundary, not proof that every nested file has that role.
    filename_tokens = _identifier_tokens(source.stem)
    parent_tokens = _identifier_tokens(source.parent.name)
    if not filename_tokens or filename_tokens[-1] in {"init", "index"}:
        return None
    if set(parent_tokens) & {
        "model",
        "models",
        "schema",
        "schemas",
        "entity",
        "entities",
    }:
        return None
    # In filenames, only a role suffix is meaningful. This rejects names such
    # as repositoryErrors.js and RepositoryArtifact.js. Plural role names are
    # accepted as directory boundaries but not as resource-named files such as
    # api/v1/repositories.py.
    boundary_tokens = (filename_tokens[-1], *reversed(parent_tokens))
    for token in boundary_tokens:
        for role, role_tokens in _ROLE_PATH_TOKENS:
            if token in role_tokens and not (
                token == filename_tokens[-1] and token.endswith("s")
            ):
                return role, token
    return None


def _architectural_boundary_name(path: str, role: str) -> str:
    source = PurePosixPath(path)
    stem_tokens = list(_identifier_tokens(source.stem))
    generic = set().union(*(tokens for _, tokens in _ROLE_PATH_TOKENS))
    meaningful = [token for token in stem_tokens if token not in generic]
    if not meaningful:
        structural = generic | {
            "application",
            "domain",
            "infra",
            "infrastructure",
            "src",
            "api",
            "v1",
            "v2",
        }
        for parent in source.parents:
            contextual = [
                token
                for token in _identifier_tokens(parent.name)
                if token not in structural
            ]
            if contextual:
                meaningful = contextual
                break
    role_label = {
        "controller": "Controller",
        "data_repository": "Repository",
        "service": "Service",
        "worker": "Worker",
    }[role]
    prefix = " ".join(token.capitalize() for token in meaningful)
    return f"{prefix} {role_label}".strip()


def map_ir_evidence(snapshot_id: UUID, source: IREvidence) -> ArchitectureEvidence:
    source_range = None
    if source.source_range is not None:
        source_range = {
            "start_byte": source.source_range.start_byte,
            "end_byte": source.source_range.end_byte,
            "start_line": source.source_range.start_line,
            "end_line": source.source_range.end_line,
            "start_column": source.source_range.start_column,
            "end_column": source.source_range.end_column,
        }
    return ArchitectureEvidence(
        logical_id=build_evidence_logical_id(snapshot_id, source.evidence_key),
        source_evidence_key=source.evidence_key,
        source_record_type=source.source_record_type,
        path=source.path,
        artifact_id=source.artifact_id,
        source_fact_key=source.source_fact_key,
        source_range=source_range,
        producer_id=source.parser_adapter_id,
        producer_version=source.parser_adapter_version,
        strength=ArchitectureEvidenceStrength(source.strength.value),
        polarity=ArchitectureEvidencePolarity(source.polarity),
        metadata=_evidence_metadata(source),
    )


def _evidence_metadata(source: IREvidence) -> dict[str, Any]:
    allowed_by_record = {
        "framework_detection": {"framework", "status", "version", "signals"},
        "runtime_detection": {"runtime", "target", "signals"},
        "language_detection": {"language", "confidence", "signals"},
        "framework_fact": {"fact_type"},
        "declaration_fact": {"declaration_kind", "modifiers", "decorators"},
        "import_fact": {
            "source_module",
            "relative_level",
            "imported_name",
            "local_alias",
            "is_type_only",
            "is_commonjs",
            "import_kind",
        },
        "manifest_fact": {
            "manifest_type",
            "name",
            "version",
            "scope",
            "is_dev",
        },
        "inventory_entry": {
            "role",
            "outcome",
            "category",
            "support_level",
            "is_test",
            "is_generated",
            "is_sensitive",
            "reason_codes",
        },
        "reference_fact": {"reference_kind", "target_name"},
        "syntax_document": {"language", "parse_status"},
    }
    allowed = allowed_by_record.get(source.source_record_type, set())
    metadata = {key: value for key, value in source.metadata.items() if key in allowed}
    metadata.update(
        {
            "framework_name": source.framework_name,
            "grammar_abi_version": source.grammar_abi_version,
            "supporting_fact_keys": source.supporting_fact_keys,
            "upstream_analyzer_version": source.upstream_analyzer_version,
            "m3_transformation_version": source.m3_transformation_version,
        }
    )
    return metadata


_FRAMEWORK_IMPORT_PREFIXES: dict[str, tuple[str, ...]] = {
    "django": ("django",),
    "express": ("express",),
    "fastapi": ("fastapi",),
    "flask": ("flask",),
    "nestjs": ("@nestjs/",),
    "nextjs": ("next", "next/"),
    "react": ("react", "react/", "react-dom", "react-dom/"),
}


@dataclass(frozen=True)
class _ApplicationScopeIndex:
    """Deterministic M4-owned application boundary resolution over F3 evidence.

    F3 intentionally does not assign canonical cross-file application identity.
    This index combines confirmed framework evidence, source paths and React
    component evidence without mutating the frozen F3 document.
    """

    frameworks: tuple[str, ...]
    scope_by_framework: dict[str, str]
    roots_by_framework: dict[str, tuple[str, ...]]
    frameworks_by_path: dict[str, tuple[str, ...]]
    application_evidence_keys: dict[str, tuple[str, ...]]
    route_prefixes_by_module: dict[str, str]
    route_paths: frozenset[str]

    @classmethod
    def build(cls, document: IRDocument) -> _ApplicationScopeIndex:
        confirmed: set[str] = set()
        detection_keys: dict[str, list[str]] = defaultdict(list)
        paths: dict[str, set[str]] = defaultdict(set)
        path_frameworks: dict[str, set[str]] = defaultdict(set)
        supporting_keys: dict[str, set[str]] = defaultdict(set)
        route_paths: set[str] = set()

        for evidence in document.evidence:
            if evidence.source_record_type != "framework_detection":
                continue
            framework = evidence.metadata.get("framework")
            if not isinstance(framework, str):
                continue
            if evidence.metadata.get("status") != "confirmed":
                continue
            confirmed.add(framework)
            detection_keys[framework].append(evidence.evidence_key)
            for signal in evidence.metadata.get("signals", ()):
                if isinstance(signal, str) and signal.startswith("path_signal:"):
                    path = _normalized_source_path(signal.removeprefix("path_signal:"))
                    if path is not None and _is_application_scope_path(path):
                        paths[framework].add(path)

        react_keys: set[str] = set()
        react_paths: set[str] = set()
        for evidence in document.evidence:
            path = _normalized_source_path(evidence.path)
            production_path = (
                path if path is not None and _is_application_scope_path(path) else None
            )
            detected: set[str] = set()
            if evidence.source_record_type == "framework_fact" and isinstance(
                evidence.framework_name, str
            ):
                detected.add(evidence.framework_name)
                if (
                    production_path is not None
                    and evidence.framework_name == "fastapi"
                    and evidence.metadata.get("fact_type") == "route"
                    and evidence.metadata.get("details", {}).get("reference_kind")
                    == "decorator"
                ):
                    route_paths.add(production_path)
            if evidence.source_record_type == "import_fact":
                source_module = evidence.metadata.get("source_module")
                if isinstance(source_module, str):
                    detected.update(_frameworks_for_import(source_module))
            if (
                evidence.source_record_type == "declaration_fact"
                and evidence.metadata.get("declaration_kind") == "react_component"
            ):
                detected.add("react")

            if "react" in detected and production_path is not None:
                react_keys.add(evidence.evidence_key)
                react_paths.add(production_path)

            for framework in detected:
                if framework != "react" and framework not in confirmed:
                    continue
                if production_path is not None:
                    paths[framework].add(production_path)
                    path_frameworks[production_path].add(framework)
                else:
                    continue
                supporting_keys[framework].add(evidence.evidence_key)

        # Next.js is already the stronger full-stack React application boundary.
        if react_paths and "nextjs" not in confirmed:
            confirmed.add("react")
            paths["react"].update(react_paths)
            supporting_keys["react"].update(react_keys)

        frameworks = tuple(sorted(confirmed))
        scope_by_framework = {
            framework: f"root:{framework}" for framework in frameworks
        }
        roots_by_framework = {
            framework: _boundary_roots(paths.get(framework, set()))
            for framework in frameworks
        }
        evidence_keys = {
            framework: tuple(
                sorted(
                    set(detection_keys.get(framework, ()))
                    | supporting_keys.get(framework, set())
                )
            )
            for framework in frameworks
        }
        return cls(
            frameworks=frameworks,
            scope_by_framework=scope_by_framework,
            roots_by_framework=roots_by_framework,
            frameworks_by_path={
                path: tuple(sorted(values))
                for path, values in sorted(path_frameworks.items())
            },
            application_evidence_keys=evidence_keys,
            route_prefixes_by_module=_express_route_mounts(document),
            route_paths=frozenset(route_paths),
        )

    def framework_for_entity(
        self,
        entity: IREntity,
        evidence_by_key: dict[str, IREvidence],
    ) -> str | None:
        if entity.framework in self.scope_by_framework:
            return entity.framework

        paths = _entity_source_paths(entity, evidence_by_key)
        exact = {
            framework
            for path in paths
            for framework in self.frameworks_by_path.get(path, ())
        }
        if len(exact) == 1:
            return next(iter(exact))

        matches: list[tuple[int, str]] = []
        for framework, roots in self.roots_by_framework.items():
            for root in roots:
                if any(_path_is_within(path, root) for path in paths):
                    matches.append((len(PurePosixPath(root).parts), framework))
        if matches:
            longest = max(length for length, _ in matches)
            strongest = {
                framework for length, framework in matches if length == longest
            }
            if len(strongest) == 1:
                return next(iter(strongest))
        return None

    def scope_for_entity(
        self,
        entity: IREntity,
        evidence_by_key: dict[str, IREvidence],
    ) -> str | None:
        framework = self.framework_for_entity(entity, evidence_by_key)
        return self.scope_by_framework.get(framework) if framework is not None else None

    def scope_for_path(self, path: str) -> str | None:
        normalized = _normalized_source_path(path)
        if normalized is None:
            return None
        exact = set(self.frameworks_by_path.get(normalized, ()))
        if len(exact) == 1:
            return self.scope_by_framework[next(iter(exact))]
        matches: list[tuple[int, str]] = []
        for framework, roots in self.roots_by_framework.items():
            for root in roots:
                if _path_is_within(normalized, root):
                    matches.append((len(PurePosixPath(root).parts), framework))
        if not matches:
            return None
        longest = max(length for length, _ in matches)
        strongest = {framework for length, framework in matches if length == longest}
        if len(strongest) != 1:
            return None
        return self.scope_by_framework[next(iter(strongest))]

    def source_root(self, framework: str) -> str | None:
        roots = self.roots_by_framework.get(framework, ())
        return roots[0] if len(roots) == 1 else None

    def with_resolved_route_path(self, entity: IREntity) -> IREntity:
        if entity.kind != IREntityKind.ENDPOINT or entity.framework != "express":
            return entity
        if not entity.qualified_name:
            return entity
        module_path = entity.qualified_name.split("::", maxsplit=1)[0]
        prefix = self.route_prefixes_by_module.get(
            _without_source_extension(module_path)
        )
        route = entity.metadata.get("path") or entity.metadata.get("route_path")
        if prefix is None or not isinstance(route, str):
            return entity
        mounted_path = normalize_route_path(f"{prefix.rstrip('/')}/{route.lstrip('/')}")
        return replace(
            entity,
            name=mounted_path,
            qualified_name=f"{module_path}::{mounted_path}",
            metadata={
                **entity.metadata,
                "path": mounted_path,
                "mount_path": prefix,
                "declared_path": normalize_route_path(route),
            },
        )


def _express_route_mounts(document: IRDocument) -> dict[str, str]:
    """Resolve static ``app.use('/prefix', importedRouter)`` declarations."""
    module_paths = {
        entity.ir_key: entity.qualified_name
        for entity in document.entities
        if entity.kind == IREntityKind.MODULE and entity.qualified_name
    }
    imports: dict[tuple[str, str], str] = {}
    mounts: list[tuple[str, str, str]] = []
    for relationship in document.relationships:
        if relationship.kind == IRRelationshipKind.IMPORTS:
            alias = relationship.metadata.get("local_alias")
            descriptor = relationship.metadata.get("source_module")
            if isinstance(alias, str) and isinstance(descriptor, str):
                imports[(relationship.source_key, alias)] = descriptor
        elif (
            relationship.kind == IRRelationshipKind.USES_FRAMEWORK
            and relationship.metadata.get("framework") == "express"
            and relationship.metadata.get("fact_type") == "middleware"
        ):
            prefix = relationship.metadata.get("path")
            target = relationship.metadata.get("mount_target")
            if isinstance(prefix, str) and isinstance(target, str):
                mounts.append((relationship.source_key, target, prefix))

    output: dict[str, str] = {}
    for source_key, target, prefix in sorted(mounts):
        descriptor = imports.get((source_key, target))
        source_path = module_paths.get(source_key)
        if descriptor is None or source_path is None or not descriptor.startswith("."):
            continue
        target_path = _resolve_relative_source_path(source_path, descriptor)
        existing = output.get(target_path)
        if existing is None or prefix < existing:
            output[target_path] = normalize_route_path(prefix)
    return output


def _resolve_relative_source_path(source_path: str, descriptor: str) -> str:
    parts = list(PurePosixPath(source_path).parent.parts)
    for part in PurePosixPath(descriptor.replace("\\", "/")).parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return _without_source_extension("/".join(parts))


def _without_source_extension(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".py"}:
        return path[: -len(suffix)]
    return path


def _frameworks_for_import(source_module: str) -> set[str]:
    matches: set[str] = set()
    for framework, prefixes in _FRAMEWORK_IMPORT_PREFIXES.items():
        if any(
            (
                source_module.startswith(prefix)
                if prefix.endswith("/")
                else source_module == prefix
            )
            for prefix in prefixes
        ):
            matches.add(framework)
    return matches


def _normalized_source_path(path: str) -> str | None:
    normalized = path.replace("\\", "/").strip("/")
    if not normalized or normalized == "root":
        return None
    return normalized


def _is_application_scope_path(path: str) -> bool:
    return not (set(_identifier_tokens(path)) & _APPLICATION_SCOPE_EXCLUDED_PATH_TOKENS)


def _boundary_roots(paths: set[str]) -> tuple[str, ...]:
    parents = [PurePosixPath(path).parent.parts for path in sorted(paths)]
    if not parents:
        return ()
    common: list[str] = []
    for parts in zip(*parents, strict=False):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    # Versioned API packages are interface subtrees, not application roots.
    # Widen ``backend/api/v1`` to ``backend/api`` so adjacent application
    # services remain within the same evidence-backed FastAPI boundary.
    if common and re.fullmatch(r"v\d+", common[-1], flags=re.IGNORECASE):
        common.pop()
    root = "/".join(common)
    return (root,) if root and root != "." else ()


def _entity_source_paths(
    entity: IREntity,
    evidence_by_key: dict[str, IREvidence],
) -> tuple[str, ...]:
    paths = {
        path
        for key in entity.evidence_keys
        if (evidence := evidence_by_key.get(key)) is not None
        if (path := _normalized_source_path(evidence.path)) is not None
    }
    if entity.qualified_name:
        qualified_path = _normalized_source_path(
            entity.qualified_name.split("::", maxsplit=1)[0]
        )
        if qualified_path is not None and "/" in qualified_path:
            paths.add(qualified_path)
    return tuple(sorted(paths))


def _path_is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(f"{root}/")


def _root_application_candidates(
    document: IRDocument,
    evidence_by_key: dict[str, IREvidence],
    scope_index: _ApplicationScopeIndex,
) -> tuple[ArchitectureEntity, ...]:
    candidates: list[ArchitectureEntity] = []
    for framework in scope_index.frameworks:
        source_keys = scope_index.application_evidence_keys.get(framework, ())
        sources = tuple(evidence_by_key[key] for key in source_keys)
        if not sources:
            continue
        application_namespace = scope_index.scope_by_framework[framework]
        kind = (
            ArchitectureEntityKind.FRONTEND_APPLICATION
            if framework in {"nextjs", "react"}
            else ArchitectureEntityKind.APPLICATION
        )
        semantic = {
            "kind": kind.value,
            "namespace": ("repository_root",),
            "anchor": (framework, "application"),
        }
        evidence = tuple(
            map_ir_evidence(document.snapshot_id, source) for source in sources
        )
        candidates.append(
            ArchitectureEntity(
                logical_id=build_entity_logical_id(
                    project_id=document.project_id,
                    repository_id=document.repository_id,
                    kind=kind,
                    namespace_parts=("repository_root",),
                    anchor_parts=(framework, "application"),
                ),
                semantic_signature=semantic_signature(semantic),
                kind=kind,
                name=f"{framework} application",
                namespace=("repository_root",),
                status=(
                    ArchitectureFactStatus.CONFLICTING
                    if any(
                        item.polarity == ArchitectureEvidencePolarity.CONFLICTING
                        for item in evidence
                    )
                    else ArchitectureFactStatus.SUPPORTED
                ),
                evidence_ids=tuple(item.logical_id for item in evidence),
                source_ir_keys=(),
                metadata={
                    "application_namespace": application_namespace,
                    "framework": framework,
                    "source_root": scope_index.source_root(framework),
                    "promotion_rule_id": "m4.application.confirmed_framework_root.v1",
                },
            )
        )
    return tuple(candidates)


_DATABASE_DEPENDENCIES: dict[str, tuple[str, str]] = {
    "@elastic/elasticsearch": ("elasticsearch", "Elasticsearch"),
    "asyncpg": ("postgresql", "PostgreSQL"),
    "elasticsearch": ("elasticsearch", "Elasticsearch"),
    "mongodb": ("mongodb", "MongoDB"),
    "mongoose": ("mongodb", "MongoDB"),
    "motor": ("mongodb", "MongoDB"),
    "neo4j": ("neo4j", "Neo4j"),
    "mysql": ("mysql", "MySQL"),
    "mysql2": ("mysql", "MySQL"),
    "pg": ("postgresql", "PostgreSQL"),
    "postgres": ("postgresql", "PostgreSQL"),
    "psycopg": ("postgresql", "PostgreSQL"),
    "psycopg2": ("postgresql", "PostgreSQL"),
    "pymongo": ("mongodb", "MongoDB"),
    "pymysql": ("mysql", "MySQL"),
    "redis": ("redis", "Redis"),
}

_EXTERNAL_SERVICE_DEPENDENCIES: dict[str, tuple[str, str]] = {
    "@aws-sdk/client-s3": ("amazon-s3", "Amazon S3"),
}

_DEPLOYMENT_SERVICES = {
    "postgresql": (ArchitectureEntityKind.DATABASE, "PostgreSQL"),
    "mongodb": (ArchitectureEntityKind.DATABASE, "MongoDB"),
    "neo4j": (ArchitectureEntityKind.DATABASE, "Neo4j"),
    "mysql": (ArchitectureEntityKind.DATABASE, "MySQL"),
    "mariadb": (ArchitectureEntityKind.DATABASE, "MariaDB"),
    "rabbitmq": (ArchitectureEntityKind.MESSAGE_BROKER, "RabbitMQ"),
    "redis": (ArchitectureEntityKind.DATABASE, "Redis"),
    "elasticsearch": (ArchitectureEntityKind.DATABASE, "Elasticsearch"),
}

# Container-side ports are distinct from published host ports.  A matching
# service name alone is not enough to identify a configured endpoint.
_DEPLOYMENT_DEFAULT_PORTS: dict[str, frozenset[int]] = {
    "postgresql": frozenset({5432}),
    "mongodb": frozenset({27017}),
    "neo4j": frozenset({7687}),
    "mysql": frozenset({3306}),
    "mariadb": frozenset({3306}),
    "rabbitmq": frozenset({5672, 5671}),
    "redis": frozenset({6379, 6380}),
    "elasticsearch": frozenset({9200}),
}

_CONFIGURATION_DATABASES = {
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "oracle": "Oracle",
    "neo4j": "Neo4j",
    "elasticsearch": "Elasticsearch",
}


def _manifest_applies_to_source(evidence: IREvidence, source_path: str) -> bool:
    manifest_path = _normalized_source_path(evidence.path)
    if manifest_path is None:
        return False
    manifest_root = str(PurePosixPath(manifest_path).parent)
    return manifest_root == "." or _path_is_within(source_path, manifest_root)


def _import_scope_evidence(
    evidence: tuple[IREvidence, ...], scope_index: _ApplicationScopeIndex
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Resolve unique Python module ownership through recorded absolute imports.

    The result is static reachability, not proof that a call executed. Older
    IR without import levels, ambiguous modules and shared imports are omitted.
    """
    paths = {
        path
        for item in evidence
        if (path := _normalized_source_path(item.path)) is not None
        and path.endswith(".py")
        and _is_application_scope_path(path)
    }
    modules: dict[str, set[str]] = defaultdict(set)
    for path in paths:
        module = path[:-3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[: -len(".__init__")]
        modules[module].add(path)
    edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for item in evidence:
        source = _normalized_source_path(item.path)
        source_module = item.metadata.get("source_module")
        if (
            item.source_record_type != "import_fact"
            or source not in paths
            or item.metadata.get("relative_level") != 0
            or item.metadata.get("is_type_only") is True
            or not isinstance(source_module, str)
            or len(modules.get(source_module, ())) != 1
        ):
            continue
        target = next(iter(modules[source_module]))
        edges[source].append((target, item.evidence_key))
    for targets in edges.values():
        targets.sort()
    reached: dict[str, dict[str, tuple[str, ...]]] = defaultdict(dict)
    queue: deque[tuple[str, str]] = deque()
    for path in sorted(paths):
        scope = scope_index.scope_for_path(path)
        if scope is not None:
            reached[path][scope] = ()
            queue.append((path, scope))
    while queue:
        path, scope = queue.popleft()
        chain = reached[path][scope]
        for target, evidence_key in edges.get(path, ()):
            if scope not in reached[target]:
                reached[target][scope] = (*chain, evidence_key)
                queue.append((target, scope))
    return {
        path: next(iter(scopes.items()))
        for path, scopes in reached.items()
        if len(scopes) == 1 and next(iter(scopes.values()))
    }


def _hash_identifier(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parse_safe_json(value: object) -> dict[str, Any] | None:
    if not isinstance(value, str) or not value.startswith("{"):
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass(frozen=True)
class _DeploymentRecord:
    evidence: IREvidence
    engine: str
    service: str
    host_hashes: frozenset[str]
    host_ports: frozenset[int]
    container_ports: frozenset[int]
    db_hash: str | None
    is_compose: bool


@dataclass(frozen=True)
class _EndpointCandidateInput:
    engine: str
    alias: str
    path: str
    scope: str | None
    desc: dict[str, Any] | None
    legacy_fingerprint: str | None
    evidence_ids: tuple[str, ...]
    promotion_rule_id: str
    is_settings_default: bool = False
    compose_origin: str | None = None
    provider_key: tuple[str, str, str] | None = None


@dataclass(frozen=True)
class _BrokerCandidateInput:
    protocol: str
    alias: str
    caller_path: str
    scope: str | None
    desc: dict[str, Any] | None
    evidence_ids: tuple[str, ...]
    promotion_rule_id: str
    is_settings_default: bool = False
    compose_origin: str | None = None
    provider_key: tuple[str, str, str] | None = None


def _build_deployment_records(
    deployments: list[IREvidence],
) -> tuple[
    list[_DeploymentRecord],
    dict[tuple[str, str], list[_DeploymentRecord]],
    dict[tuple[str, int], list[_DeploymentRecord]],
]:
    records: list[_DeploymentRecord] = []
    by_engine_host: dict[tuple[str, str], list[_DeploymentRecord]] = defaultdict(list)
    by_engine_port: dict[tuple[str, int], list[_DeploymentRecord]] = defaultdict(list)
    for ev in sorted(deployments, key=lambda item: item.evidence_key):
        engine = ev.metadata.get("name")
        service = ev.metadata.get("scope")
        if (
            not isinstance(engine, str)
            or engine not in _DEPLOYMENT_SERVICES
            or not isinstance(service, str)
        ):
            continue
        meta = _parse_safe_json(ev.metadata.get("version")) or {}
        hosts = {item for item in meta.get("hosts", ()) if isinstance(item, str)}
        if "/" not in service:
            hosts.add(_hash_identifier(service.lower()))
        ports: set[int] = set()
        container_ports: set[int] = set()
        for pair in meta.get("ports", ()):
            if (
                isinstance(pair, list)
                and len(pair) == 2
                and isinstance(pair[0], int)
                and isinstance(pair[1], int)
            ):
                ports.add(pair[0])
                container_ports.add(pair[1])
        db_hash = meta.get("db") if isinstance(meta.get("db"), str) else None
        is_compose = ev.metadata.get("manifest_type") == "compose_service"
        rec = _DeploymentRecord(
            evidence=ev,
            engine=engine,
            service=service,
            host_hashes=frozenset(hosts),
            host_ports=frozenset(ports),
            container_ports=frozenset(container_ports),
            db_hash=db_hash,
            is_compose=is_compose,
        )
        records.append(rec)
        if is_compose:
            for host_hash in rec.host_hashes:
                by_engine_host[(engine, host_hash)].append(rec)
            for host_port in rec.host_ports:
                by_engine_port[(engine, host_port)].append(rec)
    return records, by_engine_host, by_engine_port


def _match_compose_deployments(
    engine: str,
    desc: dict[str, Any] | None,
    scope: str | None,
    by_engine_host: dict[tuple[str, str], list[_DeploymentRecord]],
    by_engine_port: dict[tuple[str, int], list[_DeploymentRecord]],
    compose_app_scopes: set[str],
    compose_origin: str | None = None,
) -> list[_DeploymentRecord]:
    if desc is None:
        return []
    if not desc.get("local"):
        host_hash = desc.get("h")
        port = desc.get("p")
        if isinstance(host_hash, str) and isinstance(port, int):
            matches = by_engine_host.get((engine, host_hash), [])
            return [
                item
                for item in matches
                if (compose_origin is None or item.evidence.path == compose_origin)
                and port
                in (
                    _DEPLOYMENT_DEFAULT_PORTS.get(engine, frozenset())
                    | item.container_ports
                )
            ]
        return []
    if scope is not None and scope in compose_app_scopes:
        return []
    host_port = desc.get("p")
    if isinstance(host_port, int):
        matches = by_engine_port.get((engine, host_port), [])
        return [
            item
            for item in matches
            if compose_origin is None or item.evidence.path == compose_origin
        ]
    return []


def _dependency_candidates(
    document: IRDocument,
    evidence_by_key: dict[str, IREvidence],
    scope_index: _ApplicationScopeIndex,
) -> tuple[ArchitectureEntity, ...]:
    """Promote manifest-declared dependencies, configs and deployments."""
    manifests: dict[str, list[IREvidence]] = defaultdict(list)
    deployments: list[IREvidence] = []
    configurations: list[IREvidence] = []
    db_endpoint_details: dict[tuple[str, str], dict[str, Any]] = {}
    broker_configurations: list[IREvidence] = []
    broker_defaults: list[IREvidence] = []
    broker_endpoints: dict[tuple[str, str], dict[str, Any]] = {}
    broker_references: list[IREvidence] = []
    neo4j_defaults: list[IREvidence] = []
    neo4j_references: list[IREvidence] = []
    database_defaults: list[IREvidence] = []
    sqlalchemy_references: list[IREvidence] = []
    prisma_datasources: list[IREvidence] = []
    compose_depends_on: list[IREvidence] = []
    compose_build_contexts: list[IREvidence] = []
    django_settings_refs: list[IREvidence] = []
    celery_task_defs: list[IREvidence] = []
    celery_task_dispatches: list[IREvidence] = []
    celery_queue_routes: list[IREvidence] = []
    active_db_usage_paths: set[str] = set()
    settings_env_fields: dict[tuple[str, str, str], list[tuple[str, IREvidence]]] = (
        defaultdict(list)
    )
    settings_provider_aliases: dict[tuple[str, str], tuple[str, str, IREvidence]] = {}
    compose_env_by_var: dict[str, list[tuple[str, dict[str, Any], IREvidence]]] = (
        defaultdict(list)
    )
    imports: list[tuple[str, IREvidence]] = []
    references_by_binding: dict[tuple[str, str], list[IREvidence]] = defaultdict(list)
    for evidence in evidence_by_key.values():
        if evidence.source_record_type == "manifest_fact":
            mtype = evidence.metadata.get("manifest_type")
            if mtype == "compose_env_endpoint":
                scope_key = evidence.metadata.get("scope")
                eng = evidence.metadata.get("name")
                parsed = _parse_safe_json(evidence.metadata.get("version"))
                if (
                    isinstance(scope_key, str)
                    and ":" in scope_key
                    and isinstance(eng, str)
                    and parsed is not None
                ):
                    env_var = scope_key.split(":", 1)[1].upper()
                    compose_env_by_var[env_var].append((eng, parsed, evidence))
                continue
            if mtype == "settings_env_field":
                cls_or_prov = evidence.metadata.get("scope")
                attr = evidence.metadata.get("version")
                raw_env_var = evidence.metadata.get("name")
                if (
                    isinstance(cls_or_prov, str)
                    and isinstance(attr, str)
                    and isinstance(raw_env_var, str)
                ):
                    settings_env_fields[(evidence.path, cls_or_prov, attr)].append(
                        (raw_env_var.upper(), evidence)
                    )
                continue
            if mtype == "settings_provider_alias":
                target_spec = evidence.metadata.get("scope")
                fn_name = evidence.metadata.get("version")
                if (
                    isinstance(target_spec, str)
                    and ":" in target_spec
                    and isinstance(fn_name, str)
                ):
                    target_mod, target_cls = target_spec.split(":", 1)
                    target_path = target_mod.replace(".", "/") + ".py"
                    settings_provider_aliases[(evidence.path, fn_name)] = (
                        target_path,
                        target_cls,
                        evidence,
                    )
                continue
            if mtype == "settings_broker_default":
                broker_defaults.append(evidence)
                continue
            if mtype == "settings_broker_endpoint":
                scope_key = evidence.metadata.get("scope")
                parsed = _parse_safe_json(evidence.metadata.get("version"))
                if isinstance(scope_key, str) and parsed is not None:
                    broker_endpoints[(evidence.path, scope_key)] = parsed
                continue
            if mtype == "celery_broker_settings_reference":
                broker_references.append(evidence)
                continue
            if mtype == "celery_broker_configuration":
                broker_configurations.append(evidence)
                continue
            if mtype == "database_endpoint_details":
                scope_key = evidence.metadata.get("scope")
                parsed = _parse_safe_json(evidence.metadata.get("version"))
                if isinstance(scope_key, str) and parsed is not None:
                    db_endpoint_details[(evidence.path, scope_key)] = parsed
                continue
            if mtype == "settings_neo4j_default":
                neo4j_defaults.append(evidence)
                continue
            if mtype == "neo4j_settings_reference":
                neo4j_references.append(evidence)
                continue
            if mtype == "settings_database_default":
                database_defaults.append(evidence)
                continue
            if mtype == "sqlalchemy_settings_reference":
                sqlalchemy_references.append(evidence)
                continue
            if mtype == "prisma_datasource":
                prisma_datasources.append(evidence)
                continue
            if mtype == "compose_depends_on":
                compose_depends_on.append(evidence)
                continue
            if mtype == "compose_build_context":
                compose_build_contexts.append(evidence)
                continue
            if mtype == "django_settings_module":
                django_settings_refs.append(evidence)
                continue
            if mtype == "celery_task_definition":
                celery_task_defs.append(evidence)
                continue
            if mtype == "celery_task_dispatch":
                celery_task_dispatches.append(evidence)
                continue
            if mtype == "celery_queue_route":
                celery_queue_routes.append(evidence)
                continue
            if mtype in {
                "database_configuration",
                "sqlalchemy_database_configuration",
                "neo4j_database_configuration",
                "elasticsearch_database_configuration",
            }:
                configurations.append(evidence)
                continue
            if mtype in {"compose_service", "kubernetes_workload"}:
                deployments.append(evidence)
                continue
            name = evidence.metadata.get("name")
            if isinstance(name, str) and evidence.metadata.get("is_dev") is not True:
                manifests[name.lower()].append(evidence)
        elif evidence.source_record_type == "import_fact":
            source_module = evidence.metadata.get("source_module")
            if isinstance(source_module, str):
                imports.append((source_module, evidence))
                if source_module == "sqlite3" or source_module.startswith("sqlite3."):
                    active_db_usage_paths.add(evidence.path)
        elif evidence.source_record_type == "reference_fact":
            target = evidence.metadata.get("target_name")
            ref_kind = evidence.metadata.get("reference_kind")
            if isinstance(target, str):
                if (
                    ref_kind == "inheritance" and target in {"Model", "models.Model"}
                ) or (
                    ".objects." in target
                    or "connection.cursor" in target
                    or target.startswith("connections[")
                ):
                    active_db_usage_paths.add(evidence.path)
            if (
                isinstance(target, str)
                and "." in target
                and ref_kind in {"attribute", "call"}
            ):
                references_by_binding[(evidence.path, target.split(".", 1)[0])].append(
                    evidence
                )

    def import_binding(module: str, item: IREvidence) -> str:
        for name in (
            item.metadata.get("local_alias"),
            item.metadata.get("imported_name"),
        ):
            if isinstance(name, str) and name:
                return name
        return module.split(".")[0]

    binding_modules: dict[tuple[str, str], set[str]] = defaultdict(set)
    for module, item in imports:
        binding_modules[(item.path, import_binding(module, item))].add(module)

    imported_scopes = _import_scope_evidence(document.evidence, scope_index)
    grouped: dict[tuple[str, str], tuple[str, set[str]]] = {}
    client_references: dict[tuple[str, str], set[str]] = defaultdict(set)
    for source_module, import_evidence in imports:
        via_import = imported_scopes.get(import_evidence.path)
        scope = scope_index.scope_for_path(import_evidence.path) or (
            via_import[0] if via_import else None
        )
        if scope is None:
            continue
        source_path = _normalized_source_path(import_evidence.path)
        if source_path is None or not _is_application_scope_path(source_path):
            continue

        matches = [
            name
            for name in manifests
            if _dependency_name_matches_import(name, source_module)
            and any(
                _manifest_applies_to_source(item, source_path)
                for item in manifests[name]
            )
        ]
        if len(matches) != 1:
            continue
        dependency_name = matches[0]
        if _frameworks_for_import(dependency_name):
            continue
        key = (scope, dependency_name)
        binding = import_binding(source_module, import_evidence)
        if len(binding_modules[(import_evidence.path, binding)]) == 1:
            for reference in references_by_binding.get(
                (import_evidence.path, binding), ()
            ):
                client_references[key].add(reference.evidence_key)
        existing = grouped.get(key)
        evidence_keys = {
            import_evidence.evidence_key,
            *(via_import[1] if via_import else ()),
            *(
                item.evidence_key
                for item in manifests[dependency_name]
                if _manifest_applies_to_source(item, source_path)
            ),
        }
        if existing is None:
            grouped[key] = (dependency_name, evidence_keys)
        else:
            existing[1].update(evidence_keys)

    (
        deployment_records,
        deployments_by_engine_host,
        deployments_by_engine_port,
    ) = _build_deployment_records(deployments)
    compose_app_scopes: set[str] = set()
    for link_ev in compose_depends_on:
        link_scope = scope_index.scope_for_path(link_ev.path)
        if link_scope is not None:
            compose_app_scopes.add(link_scope)
    matched_deployments: set[tuple[str, str]] = set()
    candidates: list[ArchitectureEntity] = []

    # Collect configured database / neo4j / elasticsearch endpoints first so
    # source-backed Neo4j usage can consolidate with them when unambiguous.
    endpoint_inputs: list[_EndpointCandidateInput] = []
    active_db_usage_scopes: set[str] = set()
    for p in active_db_usage_paths:
        sc = scope_index.scope_for_path(p) or (
            imported_scopes[p][0] if p in imported_scopes else None
        )
        if sc:
            active_db_usage_scopes.add(sc)

    django_settings_by_scope: dict[str, set[str]] = defaultdict(set)
    for ref_ev in django_settings_refs:
        mod_name = ref_ev.metadata.get("name")
        if not isinstance(mod_name, str) or not mod_name:
            continue
        sc = scope_index.scope_for_path(ref_ev.path) or (
            imported_scopes[ref_ev.path][0] if ref_ev.path in imported_scopes else None
        )
        if sc:
            django_settings_by_scope[sc].add(mod_name.replace(".", "/") + ".py")

    migration_endpoints: dict[tuple[str, str, str], list[IREvidence]] = defaultdict(
        list
    )
    for migration in configurations:
        tokens = set(_identifier_tokens(migration.path))
        if (
            not tokens.intersection({"migration", "migrations"})
            or tokens.intersection(
                {"test", "tests", "spec", "specs", "fixture", "fixtures"}
            )
            or migration.metadata.get("manifest_type")
            != "sqlalchemy_database_configuration"
        ):
            continue
        scope = scope_index.scope_for_path(migration.path)
        engine = migration.metadata.get("name")
        alias = migration.metadata.get("scope")
        if (
            not isinstance(scope, str)
            or not isinstance(engine, str)
            or not isinstance(alias, str)
        ):
            continue
        descriptor = db_endpoint_details.get((migration.path, alias))
        endpoint = descriptor.get("ep") if descriptor else None
        if isinstance(endpoint, str):
            migration_endpoints[(scope, engine, endpoint)].append(migration)

    for evidence in sorted(configurations, key=lambda item: item.evidence_key):
        configured_engine = evidence.metadata.get("name")
        config_alias = evidence.metadata.get("scope")
        if (
            not isinstance(configured_engine, str)
            or configured_engine not in _CONFIGURATION_DATABASES
            or not isinstance(config_alias, str)
            or not _is_application_scope_path(evidence.path)
        ):
            continue
        via_import = imported_scopes.get(evidence.path)
        application_scope = scope_index.scope_for_path(evidence.path) or (
            via_import[0] if via_import else None
        )
        mtype = evidence.metadata.get("manifest_type")
        desc: dict[str, Any] | None = None
        legacy_fp: str | None = None
        if mtype == "sqlalchemy_database_configuration":
            desc = db_endpoint_details.get((evidence.path, config_alias))
            ver = evidence.metadata.get("version")
            if isinstance(ver, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", ver):
                legacy_fp = ver
            rule_id = "m4.infrastructure.sqlalchemy_database_configuration.v1"
        elif mtype == "neo4j_database_configuration":
            desc = _parse_safe_json(evidence.metadata.get("version"))
            rule_id = "m4.infrastructure.neo4j_configuration.v1"
        elif mtype == "elasticsearch_database_configuration":
            desc = _parse_safe_json(evidence.metadata.get("version"))
            rule_id = "m4.infrastructure.elasticsearch_configuration.v1"
        else:
            if application_scope and application_scope in django_settings_by_scope:
                expected_suffixes = django_settings_by_scope[application_scope]
                norm_ev = _normalized_source_path(evidence.path) or evidence.path
                if not any(
                    norm_ev == suf or norm_ev.endswith(f"/{suf}")
                    for suf in expected_suffixes
                ):
                    continue
            if (
                evidence.metadata.get("version") == "starter_default"
                and application_scope not in active_db_usage_scopes
            ):
                continue
            rule_id = "m4.infrastructure.django_database_configuration.v1"
        support = {map_ir_evidence(document.snapshot_id, evidence).logical_id}
        support.update(
            map_ir_evidence(document.snapshot_id, evidence_by_key[key]).logical_id
            for key in (via_import[1] if via_import else ())
        )
        endpoint = desc.get("ep") if desc else None
        if application_scope is not None and isinstance(endpoint, str):
            support.update(
                map_ir_evidence(document.snapshot_id, migration).logical_id
                for migration in migration_endpoints.get(
                    (application_scope, configured_engine, endpoint), ()
                )
            )
        mapped_ids = tuple(sorted(support))
        endpoint_inputs.append(
            _EndpointCandidateInput(
                engine=configured_engine,
                alias=config_alias,
                path=evidence.path,
                scope=application_scope,
                desc=desc,
                legacy_fingerprint=legacy_fp,
                evidence_ids=mapped_ids,
                promotion_rule_id=rule_id,
            )
        )

    def _resolve_compose_env_override(
        env_var: str, *, expected_engines: set[str], consumer_path: str
    ) -> tuple[str, dict[str, Any], list[IREvidence]] | None:
        def scope_evidence(ev: IREvidence) -> tuple[IREvidence, ...]:
            service_and_var = ev.metadata.get("scope")
            if not isinstance(service_and_var, str) or ":" not in service_and_var:
                return ()
            service = service_and_var.split(":", 1)[0]
            roots: set[str] = set()
            links: list[IREvidence] = []
            for link in (*compose_build_contexts, *compose_depends_on):
                context = link.metadata.get("version")
                if (
                    link.path != ev.path
                    or link.metadata.get("scope") != service
                    or not isinstance(context, str)
                    or not context
                    or context.startswith("/")
                ):
                    continue
                parent = str(PurePosixPath(ev.path).parent)
                root = normpath(f"{parent}/{context}")
                if root in {"", ".", ".."} or root.startswith("../"):
                    continue
                roots.add(root)
                links.append(link)
            if len(roots) != 1:
                return ()
            root = next(iter(roots))
            if consumer_path != root and not consumer_path.startswith(f"{root}/"):
                return ()
            frameworks = {
                framework
                for path, values in scope_index.frameworks_by_path.items()
                if path == root or path.startswith(f"{root}/")
                for framework in values
            }
            if len(frameworks) != 1:
                return ()
            return tuple(links)

        items = []
        for eng, desc, ev in compose_env_by_var.get(env_var, ()):
            if eng not in expected_engines or not isinstance(desc.get("ep"), str):
                continue
            links = scope_evidence(ev)
            if links:
                items.append((eng, desc, ev, links))
        if not items:
            return None
        unique_eps = {(eng, desc["ep"]) for eng, desc, _, _ in items}
        if len(unique_eps) != 1 or len({ev.path for _, _, ev, _ in items}) != 1:
            return None
        eng, desc, _, _ = items[0]
        support = {
            item.evidence_key: item
            for _, _, ev, links in items
            for item in (ev, *links)
        }
        return eng, desc, [support[key] for key in sorted(support)]

    def _compose_evidence_origin(items: list[IREvidence]) -> str | None:
        paths = {
            item.path
            for item in items
            if item.metadata.get("manifest_type") == "compose_env_endpoint"
        }
        return next(iter(paths)) if len(paths) == 1 else None

    neo4j_defaults_by_key: dict[
        tuple[str, str, str], list[tuple[IREvidence, dict[str, Any]]]
    ] = defaultdict(list)
    for item in neo4j_defaults:
        provider = item.metadata.get("scope")
        parsed = _parse_safe_json(item.metadata.get("version"))
        if isinstance(provider, str) and parsed is not None:
            attr = parsed.get("attr")
            if isinstance(attr, str):
                neo4j_defaults_by_key[(item.path, provider, attr)].append(
                    (item, parsed)
                )
                cls_name = parsed.get("cls")
                if isinstance(cls_name, str) and cls_name != provider:
                    neo4j_defaults_by_key[(item.path, cls_name, attr)].append(
                        (item, parsed)
                    )
    for reference in sorted(neo4j_references, key=lambda item: item.evidence_key):
        ref_module = reference.metadata.get("scope")
        ref_provider = reference.metadata.get("version")
        ref_attribute = reference.metadata.get("name")
        if not all(
            isinstance(value, str)
            for value in (ref_module, ref_provider, ref_attribute)
        ):
            continue
        assert isinstance(ref_module, str) and isinstance(ref_provider, str)
        assert isinstance(ref_attribute, str)
        source_path = ref_module.replace(".", "/") + ".py"
        if not _is_application_scope_path(
            reference.path
        ) or not _is_application_scope_path(source_path):
            continue
        matching_defaults = neo4j_defaults_by_key.get(
            (source_path, ref_provider, ref_attribute), []
        )
        env_fields = settings_env_fields.get(
            (source_path, ref_provider, ref_attribute), []
        )
        effective_desc: dict[str, Any] | None = None
        ev_list: list[IREvidence] = [reference]
        is_default_only = False
        if len(matching_defaults) == 1:
            default_ev, default_desc = matching_defaults[0]
            ev_list.append(default_ev)
            effective_desc = default_desc
            is_default_only = True
            raw_env = default_desc.get("env")
            if isinstance(raw_env, str):
                override = _resolve_compose_env_override(
                    raw_env, expected_engines={"neo4j"}, consumer_path=reference.path
                )
                if override is not None:
                    _, effective_desc, comp_evs = override
                    ev_list.extend(comp_evs)
                    is_default_only = False
        elif len(env_fields) == 1:
            env_var, field_ev = env_fields[0]
            override = _resolve_compose_env_override(
                env_var, expected_engines={"neo4j"}, consumer_path=reference.path
            )
            if override is not None:
                _, effective_desc, comp_evs = override
                ev_list.extend([field_ev, *comp_evs])
        if effective_desc is None:
            continue
        via_import = imported_scopes.get(reference.path)
        app_scope = scope_index.scope_for_path(reference.path) or (
            via_import[0] if via_import else None
        )
        mapped_ids = tuple(
            sorted(
                {map_ir_evidence(document.snapshot_id, ev).logical_id for ev in ev_list}
            )
        )
        endpoint_inputs.append(
            _EndpointCandidateInput(
                engine="neo4j",
                alias=f"{ref_provider}.{ref_attribute}",
                path=reference.path,
                scope=app_scope,
                desc=effective_desc,
                legacy_fingerprint=None,
                evidence_ids=mapped_ids,
                promotion_rule_id="m4.infrastructure.neo4j_settings_default.v1",
                is_settings_default=is_default_only,
                compose_origin=_compose_evidence_origin(ev_list),
            )
        )

    db_defaults_by_key: dict[
        tuple[str, str, str], list[tuple[str, IREvidence, dict[str, Any]]]
    ] = defaultdict(list)
    for item in database_defaults:
        provider = item.metadata.get("scope")
        eng = item.metadata.get("name")
        parsed = _parse_safe_json(item.metadata.get("version"))
        if isinstance(provider, str) and isinstance(eng, str) and parsed is not None:
            attr = parsed.get("attr")
            if isinstance(attr, str):
                db_defaults_by_key[(item.path, provider, attr)].append(
                    (eng, item, parsed)
                )
                cls_name = parsed.get("cls")
                if isinstance(cls_name, str) and cls_name != provider:
                    db_defaults_by_key[(item.path, cls_name, attr)].append(
                        (eng, item, parsed)
                    )
    db_engines = {"postgresql", "mysql", "sqlite", "oracle"}
    for reference in sorted(sqlalchemy_references, key=lambda item: item.evidence_key):
        ref_module = reference.metadata.get("scope")
        ref_provider = reference.metadata.get("version")
        ref_attribute = reference.metadata.get("name")
        if not all(
            isinstance(value, str)
            for value in (ref_module, ref_provider, ref_attribute)
        ):
            continue
        assert isinstance(ref_module, str) and isinstance(ref_provider, str)
        assert isinstance(ref_attribute, str)
        source_path = ref_module.replace(".", "/") + ".py"
        ev_list = [reference]
        seen_aliases: set[tuple[str, str]] = set()
        target_source_path, target_provider = source_path, ref_provider
        for _ in range(4):
            if (target_source_path, target_provider) in seen_aliases:
                break
            seen_aliases.add((target_source_path, target_provider))
            aliased = settings_provider_aliases.get(
                (target_source_path, target_provider)
            )
            if aliased is None:
                break
            target_source_path, target_provider, alias_ev = aliased
            ev_list.append(alias_ev)
        if not _is_application_scope_path(
            reference.path
        ) or not _is_application_scope_path(target_source_path):
            continue
        matching_db_defaults = db_defaults_by_key.get(
            (target_source_path, target_provider, ref_attribute), []
        )
        env_fields = settings_env_fields.get(
            (target_source_path, target_provider, ref_attribute), []
        )
        eff_engine: str | None = None
        effective_desc = None
        is_default_only = False
        if len(matching_db_defaults) == 1:
            eff_engine, default_ev, default_desc = matching_db_defaults[0]
            ev_list.append(default_ev)
            effective_desc = default_desc
            is_default_only = True
            raw_env = default_desc.get("env")
            if isinstance(raw_env, str):
                override = _resolve_compose_env_override(
                    raw_env, expected_engines=db_engines, consumer_path=reference.path
                )
                if override is not None:
                    eff_engine, effective_desc, comp_evs = override
                    ev_list.extend(comp_evs)
                    is_default_only = False
        elif len(env_fields) == 1:
            env_var, field_ev = env_fields[0]
            override = _resolve_compose_env_override(
                env_var, expected_engines=db_engines, consumer_path=reference.path
            )
            if override is not None:
                eff_engine, effective_desc, comp_evs = override
                ev_list.extend([field_ev, *comp_evs])
            else:
                sql_drivers = {
                    "psycopg": "postgresql",
                    "psycopg2": "postgresql",
                    "psycopg2-binary": "postgresql",
                    "asyncpg": "postgresql",
                    "pymysql": "mysql",
                    "mysqlclient": "mysql",
                    "aiomysql": "mysql",
                }
                norm_ref = _normalized_source_path(reference.path) or reference.path
                inferred_engines = {
                    eng
                    for drv, eng in sql_drivers.items()
                    if any(
                        _manifest_applies_to_source(item, norm_ref)
                        for item in manifests.get(drv, ())
                    )
                }
                if len(inferred_engines) == 1:
                    eff_engine = next(iter(inferred_engines))
                    effective_desc = {"env": env_var, "local": True}
                    ev_list.append(field_ev)
                    is_default_only = True
        if eff_engine is None or effective_desc is None:
            continue
        via_import = imported_scopes.get(reference.path)
        app_scope = scope_index.scope_for_path(reference.path) or (
            via_import[0] if via_import else None
        )
        mapped_ids = tuple(
            sorted(
                {map_ir_evidence(document.snapshot_id, ev).logical_id for ev in ev_list}
            )
        )
        endpoint_inputs.append(
            _EndpointCandidateInput(
                engine=eff_engine,
                alias=f"{target_provider}.{ref_attribute}",
                path=reference.path,
                scope=app_scope,
                desc=effective_desc,
                legacy_fingerprint=None,
                evidence_ids=mapped_ids,
                promotion_rule_id="m4.infrastructure.sqlalchemy_database_configuration.v1",
                is_settings_default=is_default_only,
                compose_origin=_compose_evidence_origin(ev_list),
                provider_key=(target_source_path, target_provider, ref_attribute),
            )
        )

    if prisma_datasources:
        prisma_imports = [
            imp_ev
            for src_mod, imp_ev in imports
            if src_mod in {"@prisma/client", "prisma"}
        ]
        for ds_ev in sorted(prisma_datasources, key=lambda item: item.evidence_key):
            ds_engine = ds_ev.metadata.get("name")
            if not isinstance(ds_engine, str):
                continue
            ds_root = (
                ds_ev.path.rsplit("/prisma/", 1)[0]
                if "/prisma/" in ds_ev.path
                else ds_ev.path.rsplit("/", 1)[0] if "/" in ds_ev.path else ""
            )
            matching_imps = [
                imp
                for imp in prisma_imports
                if not ds_root
                or imp.path == ds_root
                or imp.path.startswith(f"{ds_root}/")
            ]
            if not matching_imps:
                continue
            scopes = {
                scope_index.scope_for_path(imp.path)
                or (
                    imported_scopes[imp.path][0]
                    if imp.path in imported_scopes
                    else None
                )
                for imp in matching_imps
            }
            scopes.discard(None)
            if len(scopes) != 1:
                continue
            app_scope = next(iter(scopes))
            ev_list = [ds_ev, *matching_imps]
            prisma_desc: dict[str, Any] = {"local": True}
            raw_env = ds_ev.metadata.get("version")
            if isinstance(raw_env, str) and raw_env:
                prisma_desc["env"] = raw_env
            is_default_only = True
            # Compose depends_on describes startup order, not the target of
            # the datasource URL. Leave its instance unresolved unless a
            # separately corroborated endpoint mapping is available.
            if isinstance(raw_env, str) and raw_env:
                override = _resolve_compose_env_override(
                    raw_env,
                    expected_engines={ds_engine},
                    consumer_path=matching_imps[0].path,
                )
                if override is not None:
                    _, prisma_desc, compose_evidence = override
                    ev_list.extend(compose_evidence)
                    is_default_only = False
            mapped_ids = tuple(
                sorted(
                    {
                        map_ir_evidence(document.snapshot_id, ev).logical_id
                        for ev in ev_list
                    }
                )
            )
            endpoint_inputs.append(
                _EndpointCandidateInput(
                    engine=ds_engine,
                    alias=f"prisma.{ds_engine}",
                    path=matching_imps[0].path,
                    scope=app_scope,
                    desc=prisma_desc,
                    legacy_fingerprint=None,
                    evidence_ids=mapped_ids,
                    promotion_rule_id="m4.database.prisma_datasource.v1",
                    is_settings_default=is_default_only,
                    compose_origin=_compose_evidence_origin(ev_list),
                )
            )

    # Count distinct database names targeting each deployment (to avoid
    # merging a Compose server with multiple distinct logical databases).
    dbs_per_deploy: dict[tuple[str, str], set[str]] = defaultdict(set)
    for ep_item in endpoint_inputs:
        deploys = _match_compose_deployments(
            ep_item.engine,
            ep_item.desc,
            ep_item.scope,
            deployments_by_engine_host,
            deployments_by_engine_port,
            compose_app_scopes,
            ep_item.compose_origin,
        )
        if len(deploys) == 1:
            deploy = deploys[0]
            db_hash = ep_item.desc.get("db") if ep_item.desc else None
            if isinstance(db_hash, str):
                dbs_per_deploy[(deploy.evidence.path, deploy.service)].add(db_hash)

    # Group configured endpoints by canonical key.
    @dataclass
    class _EndpointGroup:
        engine: str
        namespace: tuple[str, ...]
        anchor: tuple[str, ...]
        name: str
        status: ArchitectureFactStatus
        rule_id: str
        identity_basis: str
        evidence_ids: set[str]
        scopes: set[str]
        evidence_by_scope: dict[str, set[str]]
        deploy: _DeploymentRecord | None = None
        unresolved_reason: str | None = None
        client_reference_evidence: bool = False
        alias_for_meta: str | None = None
        is_settings_default: bool = False

    endpoint_groups: dict[
        tuple[str, tuple[str, ...], tuple[str, ...]], _EndpointGroup
    ] = {}
    for ep_item in endpoint_inputs:
        deploy_match: _DeploymentRecord | None = None
        ambiguous_deploy = False
        deploys = _match_compose_deployments(
            ep_item.engine,
            ep_item.desc,
            ep_item.scope,
            deployments_by_engine_host,
            deployments_by_engine_port,
            compose_app_scopes,
            ep_item.compose_origin,
        )
        if len(deploys) > 1:
            ambiguous_deploy = True
        elif len(deploys) == 1:
            candidate_deploy = deploys[0]
            db_hash = ep_item.desc.get("db") if ep_item.desc else None
            distinct_dbs = dbs_per_deploy.get(
                (candidate_deploy.evidence.path, candidate_deploy.service),
                set(),
            )
            if candidate_deploy.db_hash is not None and isinstance(db_hash, str):
                if candidate_deploy.db_hash == db_hash:
                    deploy_match = candidate_deploy
            elif len(distinct_dbs) <= 1:
                deploy_match = candidate_deploy

        display = _CONFIGURATION_DATABASES[ep_item.engine]
        if ambiguous_deploy:
            ns: tuple[str, ...] = ("configuration",)
            anc: tuple[str, ...] = (
                ep_item.path,
                ep_item.alias,
                ep_item.engine,
                "ambiguous",
            )
            name = f"{display} ({ep_item.alias}, unresolved)"
            status = ArchitectureFactStatus.UNRESOLVED
            basis = "ambiguous_deployment_match"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = "ambiguous_deployment_match"
        elif deploy_match is not None:
            ns = ("deployment",)
            anc = (deploy_match.evidence.path, deploy_match.service)
            name = f"{display} ({deploy_match.service}, declared)"
            status = ArchitectureFactStatus.SUPPORTED
            basis = "configuration_to_deployment_match"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = None
            matched_deployments.add((deploy_match.evidence.path, deploy_match.service))
        elif (
            ep_item.desc is not None
            and not ep_item.desc.get("local")
            and isinstance(ep_item.desc.get("ep"), str)
        ):
            ns = ("configuration",)
            anc = (ep_item.engine, ep_item.desc["ep"])
            name = f"{display} (configured endpoint)"
            status = (
                ArchitectureFactStatus.INFERRED
                if ep_item.is_settings_default
                else ArchitectureFactStatus.SUPPORTED
            )
            basis = "matching_literal_endpoint"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = None
        elif (
            ep_item.desc is not None
            and ep_item.desc.get("local")
            and isinstance(ep_item.desc.get("ep"), str)
            and ep_item.scope is not None
        ):
            ns = ("configuration", ep_item.scope)
            anc = (ep_item.engine, ep_item.desc["ep"])
            name = f"{display} (configured endpoint)"
            status = (
                ArchitectureFactStatus.INFERRED
                if ep_item.is_settings_default
                else ArchitectureFactStatus.SUPPORTED
            )
            basis = "matching_literal_endpoint"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = "unresolved" if ep_item.is_settings_default else None
        elif ep_item.legacy_fingerprint is not None and ep_item.scope is not None:
            ns = ("configuration", ep_item.scope)
            anc = (ep_item.engine, ep_item.legacy_fingerprint)
            name = f"{display} (configured endpoint)"
            status = ArchitectureFactStatus.SUPPORTED
            basis = "matching_literal_endpoint"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = None
        else:
            ns = ("configuration",)
            anc = (
                ("provider", *ep_item.provider_key, ep_item.engine)
                if ep_item.provider_key is not None
                else (ep_item.path, ep_item.alias, ep_item.engine)
            )
            name = f"{display} ({ep_item.alias}, configured)"
            status = ArchitectureFactStatus.SUPPORTED
            basis = "configuration_alias"
            rule_id = ep_item.promotion_rule_id
            unresolved_reason = "unresolved" if ep_item.is_settings_default else None

        gkey = (ArchitectureEntityKind.DATABASE.value, ns, anc)
        grp = endpoint_groups.get(gkey)
        if grp is None:
            grp = _EndpointGroup(
                engine=ep_item.engine,
                namespace=ns,
                anchor=anc,
                name=name,
                status=status,
                rule_id=rule_id,
                identity_basis=basis,
                evidence_ids=set(ep_item.evidence_ids),
                scopes={ep_item.scope} if ep_item.scope else set(),
                evidence_by_scope=(
                    {ep_item.scope: set(ep_item.evidence_ids)} if ep_item.scope else {}
                ),
                deploy=deploy_match,
                unresolved_reason=unresolved_reason,
                alias_for_meta=(
                    ep_item.alias if basis == "configuration_alias" else None
                ),
                is_settings_default=ep_item.is_settings_default,
            )
            if deploy_match is not None:
                dep_ev_id = map_ir_evidence(
                    document.snapshot_id, deploy_match.evidence
                ).logical_id
                grp.evidence_ids.add(dep_ev_id)
            endpoint_groups[gkey] = grp
        else:
            grp.evidence_ids.update(ep_item.evidence_ids)
            if ep_item.scope:
                grp.scopes.add(ep_item.scope)
                grp.evidence_by_scope.setdefault(ep_item.scope, set()).update(
                    ep_item.evidence_ids
                )
            if (
                not ep_item.is_settings_default
                and grp.status == ArchitectureFactStatus.INFERRED
            ):
                grp.status = ArchitectureFactStatus.SUPPORTED
                grp.is_settings_default = False

    # Index configured infra groups by (scope, engine) for consolidation.
    configured_groups_by_scope_engine: dict[tuple[str, str], list[_EndpointGroup]] = (
        defaultdict(list)
    )
    for grp in endpoint_groups.values():
        for sc in grp.scopes:
            configured_groups_by_scope_engine[(sc, grp.engine)].append(grp)

    for (scope, dependency_name), (_, evidence_keys) in sorted(grouped.items()):
        matching_references = client_references.get((scope, dependency_name), set())
        evidence_keys.update(matching_references)
        mapped = tuple(
            map_ir_evidence(document.snapshot_id, evidence_by_key[key])
            for key in sorted(evidence_keys)
        )
        # Goal C: Consolidate source-backed client usage with a uniquely
        # matching configured/deployed database entity in the same application scope.
        if dependency_name in _DATABASE_DEPENDENCIES:
            dep_engine, _ = _DATABASE_DEPENDENCIES[dependency_name]
            matching_groups = configured_groups_by_scope_engine.get(
                (scope, dep_engine), ()
            )
            if (matching_references or dep_engine != "neo4j") and len(
                matching_groups
            ) == 1:
                target_grp = matching_groups[0]
                mapped_id_set = {item.logical_id for item in mapped}
                target_grp.evidence_ids.update(mapped_id_set)
                target_grp.evidence_by_scope.setdefault(scope, set()).update(
                    mapped_id_set
                )
                if matching_references:
                    target_grp.client_reference_evidence = True
                continue

        namespace: tuple[str, ...]
        anchor: tuple[str, ...]
        if dependency_name in _DATABASE_DEPENDENCIES:
            engine, display_name = _DATABASE_DEPENDENCIES[dependency_name]
            kind = ArchitectureEntityKind.DATABASE
            namespace = ("database", scope)
            anchor = (engine,)
            rule_id = "m4.database.manifest_and_source_usage.v1"
            metadata: dict[str, Any] = {
                "application_namespace": scope,
                "database_engine": engine,
                "dependency_name": dependency_name,
                "usage_evidence": True,
                "client_reference_evidence": bool(matching_references),
            }
        elif dependency_name in _EXTERNAL_SERVICE_DEPENDENCIES:
            anchor_name, display_name = _EXTERNAL_SERVICE_DEPENDENCIES[dependency_name]
            kind = ArchitectureEntityKind.EXTERNAL_SERVICE
            namespace = ("external", scope)
            anchor = (anchor_name,)
            rule_id = "m4.external_service.manifest_and_source_usage.v1"
            metadata = {
                "application_namespace": scope,
                "external_kind": "service",
                "identity_anchor": anchor_name,
                "dependency_name": dependency_name,
                "usage_evidence": True,
            }
        else:
            display_name = dependency_name
            kind = ArchitectureEntityKind.LIBRARY
            namespace = ("application", scope, "dependency")
            anchor = (dependency_name,)
            rule_id = "m4.library.manifest_and_source_reference.v1"
            metadata = {
                "application_namespace": scope,
                "dependency_name": dependency_name,
                "manifest_declared": True,
                "source_referenced": True,
            }

        semantic = {
            "kind": kind.value,
            "namespace": namespace,
            "anchor": anchor,
        }
        candidates.append(
            ArchitectureEntity(
                logical_id=build_entity_logical_id(
                    project_id=document.project_id,
                    repository_id=document.repository_id,
                    kind=kind,
                    namespace_parts=namespace,
                    anchor_parts=anchor,
                ),
                semantic_signature=semantic_signature(semantic),
                kind=kind,
                name=display_name,
                namespace=namespace,
                status=ArchitectureFactStatus.SUPPORTED,
                evidence_ids=tuple(item.logical_id for item in mapped),
                source_ir_keys=(),
                metadata={**metadata, "promotion_rule_id": rule_id},
            )
        )

    # Emit consolidated configured/deployed database entities.
    for grp in sorted(
        endpoint_groups.values(),
        key=lambda g: (g.engine, g.namespace, g.anchor),
    ):
        ep_semantic: dict[str, Any] = {
            "kind": ArchitectureEntityKind.DATABASE.value,
            "namespace": grp.namespace,
            "anchor": grp.anchor,
        }
        sorted_scopes = tuple(sorted(grp.scopes))
        meta: dict[str, Any] = {
            "infrastructure_technology": grp.engine,
            "evidence_basis": (
                "deployment_declared"
                if grp.deploy is not None
                else "application_configured"
            ),
            "runtime_observed": False,
            "promotion_rule_id": grp.rule_id,
        }
        if grp.identity_basis == "configuration_alias" and grp.alias_for_meta:
            meta["configuration_alias"] = grp.alias_for_meta
        else:
            meta["identity_basis"] = grp.identity_basis
        if grp.deploy is not None:
            meta["deployment_service"] = grp.deploy.service
        if grp.unresolved_reason is not None:
            meta["identity_resolution_status"] = grp.unresolved_reason
        if grp.client_reference_evidence:
            meta["client_reference_evidence"] = True
        if grp.is_settings_default:
            meta["environment_can_override"] = True
        if len(sorted_scopes) == 1:
            meta["application_namespace"] = sorted_scopes[0]
        elif len(sorted_scopes) > 1:
            meta["application_namespaces"] = sorted_scopes
            meta["shared_across_applications"] = True
            meta["evidence_ids_by_scope"] = {
                sc: tuple(sorted(ids))
                for sc, ids in sorted(grp.evidence_by_scope.items())
            }
        candidates.append(
            ArchitectureEntity(
                logical_id=build_entity_logical_id(
                    project_id=document.project_id,
                    repository_id=document.repository_id,
                    kind=ArchitectureEntityKind.DATABASE,
                    namespace_parts=grp.namespace,
                    anchor_parts=grp.anchor,
                ),
                semantic_signature=semantic_signature(ep_semantic),
                kind=ArchitectureEntityKind.DATABASE,
                name=grp.name,
                namespace=grp.namespace,
                status=grp.status,
                evidence_ids=tuple(sorted(grp.evidence_ids)),
                source_ir_keys=(),
                metadata=meta,
            )
        )

    # Collect Celery / broker candidates (Goal D).
    broker_inputs: list[_BrokerCandidateInput] = []
    broker_defaults_by_key: dict[tuple[str, str, str], list[IREvidence]] = defaultdict(
        list
    )
    for item in broker_defaults:
        provider, attribute = item.metadata.get("scope"), item.metadata.get("version")
        if isinstance(provider, str) and isinstance(attribute, str):
            broker_defaults_by_key[(item.path, provider, attribute)].append(item)
    for reference in sorted(broker_references, key=lambda item: item.evidence_key):
        ref_module = reference.metadata.get("scope")
        ref_provider = reference.metadata.get("version")
        ref_attribute = reference.metadata.get("name")
        if not all(
            isinstance(value, str)
            for value in (ref_module, ref_provider, ref_attribute)
        ):
            continue
        assert isinstance(ref_module, str) and isinstance(ref_provider, str)
        assert isinstance(ref_attribute, str)
        source_path = ref_module.replace(".", "/") + ".py"
        if not _is_application_scope_path(
            reference.path
        ) or not _is_application_scope_path(source_path):
            continue
        matching_broker_defaults = broker_defaults_by_key.get(
            (source_path, ref_provider, ref_attribute), []
        )
        env_fields = settings_env_fields.get(
            (source_path, ref_provider, ref_attribute), []
        )
        protocol: str | None = None
        broker_desc: dict[str, Any] | None = None
        broker_ev_list: list[IREvidence] = [reference]
        is_default_only = False
        if len(matching_broker_defaults) == 1:
            default = matching_broker_defaults[0]
            raw_proto = default.metadata.get("name")
            if raw_proto not in {"amqp", "amqps", "redis", "rediss"}:
                continue
            protocol = str(raw_proto)
            broker_ev_list.append(default)
            broker_desc = broker_endpoints.get(
                (source_path, f"{ref_provider}:{ref_attribute}")
            )
            is_default_only = True
            raw_env = broker_desc.get("env") if isinstance(broker_desc, dict) else None
            if isinstance(raw_env, str):
                override = _resolve_compose_env_override(
                    raw_env,
                    expected_engines={"amqp", "amqps", "redis", "rediss"},
                    consumer_path=reference.path,
                )
                if override is not None:
                    protocol, broker_desc, comp_evs = override
                    broker_ev_list.extend(comp_evs)
                    is_default_only = False
        elif len(env_fields) == 1:
            env_var, field_ev = env_fields[0]
            override = _resolve_compose_env_override(
                env_var,
                expected_engines={"amqp", "amqps", "redis", "rediss"},
                consumer_path=reference.path,
            )
            if override is not None:
                protocol, broker_desc, comp_evs = override
                broker_ev_list.extend([field_ev, *comp_evs])
        if protocol is None:
            continue
        broker_scope = scope_index.scope_for_path(reference.path)
        mapped_broker_ids = tuple(
            sorted(
                {
                    map_ir_evidence(document.snapshot_id, item).logical_id
                    for item in broker_ev_list
                }
            )
        )
        broker_inputs.append(
            _BrokerCandidateInput(
                protocol=protocol,
                alias=f"{ref_provider}.{ref_attribute}",
                caller_path=reference.path,
                scope=broker_scope,
                desc=broker_desc,
                evidence_ids=mapped_broker_ids,
                promotion_rule_id="m4.infrastructure.celery_settings_default.v1",
                is_settings_default=is_default_only,
                compose_origin=_compose_evidence_origin(broker_ev_list),
            )
        )
    for broker_evidence in sorted(
        broker_configurations, key=lambda item: item.evidence_key
    ):
        protocol = broker_evidence.metadata.get("name")
        broker_alias = broker_evidence.metadata.get("scope")
        if (
            protocol not in {"amqp", "amqps", "redis", "rediss"}
            or not isinstance(broker_alias, str)
            or not _is_application_scope_path(broker_evidence.path)
        ):
            continue
        broker_scope = scope_index.scope_for_path(broker_evidence.path)
        desc = _parse_safe_json(broker_evidence.metadata.get("version"))
        mapped_id = map_ir_evidence(document.snapshot_id, broker_evidence).logical_id
        broker_inputs.append(
            _BrokerCandidateInput(
                protocol=protocol,
                alias=broker_alias,
                caller_path=broker_evidence.path,
                scope=broker_scope,
                desc=desc,
                evidence_ids=(mapped_id,),
                promotion_rule_id="m4.infrastructure.celery_broker_configuration.v1",
                is_settings_default=False,
            )
        )

    @dataclass
    class _BrokerGroup:
        protocol: str
        namespace: tuple[str, ...]
        anchor: tuple[str, ...]
        name: str
        status: ArchitectureFactStatus
        rule_id: str
        evidence_ids: set[str]
        scopes: set[str]
        worker_bindings: set[tuple[str, str]]
        evidence_by_binding: dict[tuple[str, str], set[str]]
        deploy: _DeploymentRecord | None = None
        is_settings_default: bool = False
        unresolved_status: str | None = None
        alias_for_meta: str | None = None

    broker_groups: dict[tuple[tuple[str, ...], tuple[str, ...]], _BrokerGroup] = {}
    for b_item in broker_inputs:
        target_engine = "rabbitmq" if b_item.protocol in {"amqp", "amqps"} else "redis"
        deploy_match = None
        ambiguous_deploy = False
        deploys = _match_compose_deployments(
            target_engine,
            b_item.desc,
            b_item.scope,
            deployments_by_engine_host,
            deployments_by_engine_port,
            compose_app_scopes,
            b_item.compose_origin,
        )
        if len(deploys) > 1:
            ambiguous_deploy = True
        elif len(deploys) == 1:
            deploy_match = deploys[0]
            matched_deployments.add((deploy_match.evidence.path, deploy_match.service))

        if ambiguous_deploy:
            ns = ("configuration",)
            anc = (b_item.caller_path, b_item.alias, b_item.protocol, "ambiguous")
            name = f"{b_item.protocol.upper()} broker (unresolved)"
            status = ArchitectureFactStatus.UNRESOLVED
            unresolved_status = "ambiguous_deployment_match"
        elif deploy_match is not None:
            _, display_name = _DEPLOYMENT_SERVICES[target_engine]
            ns = ("deployment",)
            anc = (deploy_match.evidence.path, deploy_match.service)
            name = f"{display_name} ({deploy_match.service}, declared)"
            status = (
                ArchitectureFactStatus.INFERRED
                if b_item.is_settings_default
                else ArchitectureFactStatus.SUPPORTED
            )
            unresolved_status = None
        elif (
            b_item.desc is not None
            and not b_item.desc.get("local")
            and isinstance(b_item.desc.get("ep"), str)
        ):
            ns = ("configuration",)
            anc = (b_item.protocol, b_item.desc["ep"])
            name = f"{b_item.protocol.upper()} broker (configured)"
            status = (
                ArchitectureFactStatus.INFERRED
                if b_item.is_settings_default
                else ArchitectureFactStatus.SUPPORTED
            )
            unresolved_status = "unresolved"
        elif b_item.is_settings_default:
            ns = ("configuration",)
            anc = (b_item.caller_path, b_item.alias, b_item.protocol)
            name = f"{b_item.protocol.upper()} broker (source default)"
            status = ArchitectureFactStatus.INFERRED
            unresolved_status = "unresolved"
        else:
            ns = ("configuration",)
            anc = (b_item.caller_path, b_item.alias, b_item.protocol)
            name = f"{b_item.protocol.upper()} broker (configured)"
            status = ArchitectureFactStatus.SUPPORTED
            unresolved_status = "unresolved"

        broker_gkey = (ns, anc)
        bgrp = broker_groups.get(broker_gkey)
        worker_binding = (b_item.scope, b_item.caller_path) if b_item.scope else None
        if bgrp is None:
            bgrp = _BrokerGroup(
                protocol=b_item.protocol,
                namespace=ns,
                anchor=anc,
                name=name,
                status=status,
                rule_id=b_item.promotion_rule_id,
                evidence_ids=set(b_item.evidence_ids),
                scopes={b_item.scope} if b_item.scope else set(),
                worker_bindings={worker_binding} if worker_binding else set(),
                evidence_by_binding=(
                    {worker_binding: set(b_item.evidence_ids)} if worker_binding else {}
                ),
                deploy=deploy_match,
                is_settings_default=b_item.is_settings_default,
                unresolved_status=unresolved_status,
                alias_for_meta=(
                    b_item.alias if not b_item.is_settings_default else None
                ),
            )
            if deploy_match is not None:
                bgrp.evidence_ids.add(
                    map_ir_evidence(
                        document.snapshot_id, deploy_match.evidence
                    ).logical_id
                )
            broker_groups[broker_gkey] = bgrp
        else:
            bgrp.evidence_ids.update(b_item.evidence_ids)
            if b_item.scope:
                bgrp.scopes.add(b_item.scope)
            if worker_binding:
                bgrp.worker_bindings.add(worker_binding)
                bgrp.evidence_by_binding.setdefault(worker_binding, set()).update(
                    b_item.evidence_ids
                )

    for bgrp in sorted(broker_groups.values(), key=lambda g: (g.namespace, g.anchor)):
        kind = (
            _DEPLOYMENT_SERVICES[bgrp.deploy.engine][0]
            if bgrp.deploy is not None
            else ArchitectureEntityKind.MESSAGE_BROKER
        )
        b_semantic: dict[str, Any] = {
            "kind": kind.value,
            "namespace": bgrp.namespace,
            "anchor": bgrp.anchor,
        }
        sorted_scopes = tuple(sorted(bgrp.scopes))
        b_meta: dict[str, Any] = {
            "broker_protocol": bgrp.protocol,
            "evidence_basis": (
                "deployment_declared"
                if bgrp.deploy is not None
                else (
                    "source_configuration_default"
                    if bgrp.is_settings_default
                    else "application_configured"
                )
            ),
            "runtime_observed": False,
            "promotion_rule_id": bgrp.rule_id,
        }
        if bgrp.deploy is not None:
            b_meta["infrastructure_technology"] = bgrp.deploy.engine
            b_meta["deployment_service"] = bgrp.deploy.service
            b_meta["identity_basis"] = "configuration_to_deployment_match"
        if bgrp.is_settings_default:
            b_meta["environment_can_override"] = True
        if bgrp.unresolved_status is not None:
            b_meta["identity_resolution_status"] = bgrp.unresolved_status
        if bgrp.alias_for_meta:
            b_meta["configuration_alias"] = bgrp.alias_for_meta
        if len(sorted_scopes) == 1:
            b_meta["application_namespace"] = sorted_scopes[0]
        elif len(sorted_scopes) > 1:
            b_meta["application_namespaces"] = sorted_scopes
            b_meta["shared_across_applications"] = True
        if bgrp.worker_bindings:
            b_meta["celery_worker_bindings"] = tuple(sorted(bgrp.worker_bindings))
            if len(bgrp.worker_bindings) == 1:
                b_meta["caller_path"] = next(iter(bgrp.worker_bindings))[1]
            b_meta["evidence_ids_by_binding"] = {
                f"{sc}::{cp}": tuple(sorted(ids))
                for (sc, cp), ids in sorted(bgrp.evidence_by_binding.items())
            }
        candidates.append(
            ArchitectureEntity(
                logical_id=build_entity_logical_id(
                    project_id=document.project_id,
                    repository_id=document.repository_id,
                    kind=kind,
                    namespace_parts=bgrp.namespace,
                    anchor_parts=bgrp.anchor,
                ),
                semantic_signature=semantic_signature(b_semantic),
                kind=kind,
                name=bgrp.name,
                namespace=bgrp.namespace,
                status=bgrp.status,
                evidence_ids=tuple(sorted(bgrp.evidence_ids)),
                source_ir_keys=(),
                metadata=b_meta,
            )
        )

    for rec in deployment_records:
        if (rec.evidence.path, rec.service) in matched_deployments:
            continue
        kind, display_name = _DEPLOYMENT_SERVICES[rec.engine]
        namespace = ("deployment",)
        anchor = (rec.evidence.path, rec.service)
        semantic = {"kind": kind.value, "namespace": namespace, "anchor": anchor}
        deployment_evidence = map_ir_evidence(document.snapshot_id, rec.evidence)
        candidates.append(
            ArchitectureEntity(
                logical_id=build_entity_logical_id(
                    project_id=document.project_id,
                    repository_id=document.repository_id,
                    kind=kind,
                    namespace_parts=namespace,
                    anchor_parts=anchor,
                ),
                semantic_signature=semantic_signature(semantic),
                kind=kind,
                name=f"{display_name} ({rec.service}, declared)",
                namespace=namespace,
                status=ArchitectureFactStatus.SUPPORTED,
                evidence_ids=(deployment_evidence.logical_id,),
                source_ir_keys=(),
                metadata={
                    "infrastructure_technology": rec.engine,
                    "deployment_service": rec.service,
                    "evidence_basis": "deployment_declared",
                    "runtime_observed": False,
                    "promotion_rule_id": (
                        "m4.infrastructure.kubernetes_declaration.v1"
                        if rec.evidence.metadata.get("manifest_type")
                        == "kubernetes_workload"
                        else "m4.infrastructure.compose_declaration.v1"
                    ),
                },
            )
        )
    broker_candidates = [
        c for c in candidates if c.kind == ArchitectureEntityKind.MESSAGE_BROKER
    ]
    if celery_task_defs and celery_task_dispatches and broker_candidates:
        route_by_task: dict[str, str] = {}
        for rt_ev in celery_queue_routes:
            tname = rt_ev.metadata.get("name")
            qref = rt_ev.metadata.get("scope")
            if isinstance(tname, str) and isinstance(qref, str):
                route_by_task[tname] = qref
        defs_by_name: dict[str, list[IREvidence]] = defaultdict(list)
        defs_by_func: dict[str, list[IREvidence]] = defaultdict(list)
        for def_ev in celery_task_defs:
            tname = def_ev.metadata.get("name")
            fname = def_ev.metadata.get("scope")
            if isinstance(tname, str):
                defs_by_name[tname].append(def_ev)
            if isinstance(fname, str):
                defs_by_func[fname].append(def_ev)

        # Group matched (dispatch, defn) pairs by (app_scope, queue_label)
        queue_groups: dict[tuple[str, str], dict[str, Any]] = {}
        for disp_ev in sorted(celery_task_dispatches, key=lambda x: x.evidence_key):
            disp_name = disp_ev.metadata.get("name")
            if not isinstance(disp_name, str):
                continue
            matched_defs = defs_by_name.get(disp_name) or defs_by_func.get(
                disp_name.rsplit(".", 1)[-1], []
            )
            if not matched_defs:
                continue
            disp_scope = scope_index.scope_for_path(disp_ev.path) or (
                imported_scopes[disp_ev.path][0]
                if disp_ev.path in imported_scopes
                else None
            )
            if disp_scope is None:
                continue
            # Prefer a broker whose application_namespace matches disp_scope;
            # otherwise use the unique broker if only 1 non-deployment broker exists.
            scoped_brokers = [
                b
                for b in broker_candidates
                if b.metadata.get("application_namespace") == disp_scope
            ]
            if len(scoped_brokers) == 1:
                broker = scoped_brokers[0]
            elif len(broker_candidates) == 1:
                broker = broker_candidates[0]
            else:
                continue

            for def_ev in matched_defs:
                tname = str(def_ev.metadata.get("name") or disp_name)
                q_label = (
                    route_by_task.get(tname)
                    or def_ev.metadata.get("version")
                    or disp_ev.metadata.get("version")
                    or "default"
                )
                if not isinstance(q_label, str) or not q_label:
                    q_label = "default"
                if q_label.startswith("settings."):
                    q_label = q_label[len("settings.") :]
                elif "." in q_label and q_label.startswith("self."):
                    q_label = tname.rsplit(".", 1)[-1]
                qg_key = (disp_scope, q_label)
                grp_data = queue_groups.setdefault(
                    qg_key,
                    {
                        "broker": broker,
                        "tasks": set(),
                        "producers": {},
                        "consumers": set(),
                        "ev_ids": set(),
                    },
                )
                grp_data["tasks"].add(tname)
                grp_data["producers"][disp_ev.path] = str(
                    disp_ev.metadata.get("scope") or disp_ev.path
                )
                grp_data["consumers"].add(def_ev.path)
                grp_data["ev_ids"].add(
                    map_ir_evidence(document.snapshot_id, disp_ev).logical_id
                )
                grp_data["ev_ids"].add(
                    map_ir_evidence(document.snapshot_id, def_ev).logical_id
                )

        seen_producer_paths: set[str] = set()
        existing_actor_paths = {
            c.metadata.get("qualified_name")
            for c in candidates
            if c.kind
            in {
                ArchitectureEntityKind.WORKER,
                ArchitectureEntityKind.SERVICE,
                ArchitectureEntityKind.COMPONENT,
            }
            and isinstance(c.metadata.get("qualified_name"), str)
        }
        seen_consumer_paths: set[str] = set(existing_actor_paths)  # type: ignore[arg-type]
        for (app_scope, q_label), gdata in sorted(queue_groups.items()):
            q_ns = ("queue", app_scope)
            q_anc = (q_label,)
            q_sem = {"kind": ArchitectureEntityKind.QUEUE.value, "ns": q_ns, "a": q_anc}
            candidates.append(
                ArchitectureEntity(
                    logical_id=build_entity_logical_id(
                        project_id=document.project_id,
                        repository_id=document.repository_id,
                        kind=ArchitectureEntityKind.QUEUE,
                        namespace_parts=q_ns,
                        anchor_parts=q_anc,
                    ),
                    semantic_signature=semantic_signature(q_sem),
                    kind=ArchitectureEntityKind.QUEUE,
                    name=f"Celery Queue ({q_label})",
                    namespace=q_ns,
                    status=ArchitectureFactStatus.INFERRED,
                    evidence_ids=tuple(sorted(gdata["ev_ids"])),
                    source_ir_keys=(),
                    metadata={
                        "application_namespace": app_scope,
                        "queue_name": q_label,
                        "broker_logical_id": gdata["broker"].logical_id,
                        "producer_paths": tuple(sorted(gdata["producers"])),
                        "consumer_paths": tuple(sorted(gdata["consumers"])),
                        "task_names": tuple(sorted(gdata["tasks"])),
                        "promotion_rule_id": "m4.infrastructure.celery_task_queue.v1",
                    },
                )
            )
            for prod_path, prod_owner in sorted(gdata["producers"].items()):
                if prod_path in seen_producer_paths:
                    continue
                seen_producer_paths.add(prod_path)
                p_ns = ("component", app_scope, "task_producer")
                p_anc = (prod_path,)
                p_sem = {
                    "kind": ArchitectureEntityKind.COMPONENT.value,
                    "ns": p_ns,
                    "a": p_anc,
                }
                prod_ev_ids = tuple(
                    sorted(
                        map_ir_evidence(document.snapshot_id, ev).logical_id
                        for ev in celery_task_dispatches
                        if ev.path == prod_path
                    )
                )
                candidates.append(
                    ArchitectureEntity(
                        logical_id=build_entity_logical_id(
                            project_id=document.project_id,
                            repository_id=document.repository_id,
                            kind=ArchitectureEntityKind.COMPONENT,
                            namespace_parts=p_ns,
                            anchor_parts=p_anc,
                        ),
                        semantic_signature=semantic_signature(p_sem),
                        kind=ArchitectureEntityKind.COMPONENT,
                        name=f"{prod_owner} (Task Producer)",
                        namespace=p_ns,
                        status=ArchitectureFactStatus.INFERRED,
                        evidence_ids=prod_ev_ids,
                        source_ir_keys=(),
                        metadata={
                            "application_namespace": app_scope,
                            "architectural_role": "task_producer",
                            "qualified_name": prod_path,
                            "promotion_rule_id": (
                                "m4.component.celery_task_producer.v1"
                            ),
                        },
                    )
                )
            for cons_path in sorted(gdata["consumers"]):
                if cons_path in seen_consumer_paths:
                    continue
                seen_consumer_paths.add(cons_path)
                c_ns = ("worker", app_scope, "task_consumer")
                c_anc = (cons_path,)
                c_sem = {
                    "kind": ArchitectureEntityKind.WORKER.value,
                    "ns": c_ns,
                    "a": c_anc,
                }
                cons_ev_ids = tuple(
                    sorted(
                        map_ir_evidence(document.snapshot_id, ev).logical_id
                        for ev in celery_task_defs
                        if ev.path == cons_path
                    )
                )
                cons_label = cons_path.rsplit("/", 1)[-1].removesuffix(".py")
                candidates.append(
                    ArchitectureEntity(
                        logical_id=build_entity_logical_id(
                            project_id=document.project_id,
                            repository_id=document.repository_id,
                            kind=ArchitectureEntityKind.WORKER,
                            namespace_parts=c_ns,
                            anchor_parts=c_anc,
                        ),
                        semantic_signature=semantic_signature(c_sem),
                        kind=ArchitectureEntityKind.WORKER,
                        name=f"{cons_label} (Task Consumer)",
                        namespace=c_ns,
                        status=ArchitectureFactStatus.INFERRED,
                        evidence_ids=cons_ev_ids,
                        source_ir_keys=(),
                        metadata={
                            "application_namespace": app_scope,
                            "architectural_role": "worker",
                            "qualified_name": cons_path,
                            "promotion_rule_id": "m4.worker.celery_task_consumer.v1",
                        },
                    )
                )

    return tuple(candidates)


def _dependency_name_matches_import(dependency_name: str, source_module: str) -> bool:
    normalized = source_module.lower()
    if dependency_name.startswith("@"):
        return normalized == dependency_name or normalized.startswith(
            f"{dependency_name}/"
        )
    return (
        normalized == dependency_name
        or normalized.startswith(f"{dependency_name}/")
        or normalized.startswith(f"{dependency_name}.")
    )


def _merge_equivalent(group: list[ArchitectureEntity]) -> ArchitectureEntity:
    first = sorted(group, key=lambda item: item.source_ir_keys)[0]
    if any(
        item.kind != first.kind or item.semantic_signature != first.semantic_signature
        for item in group
    ):
        raise ArchitectureIdentityCollisionError("non-equivalent entity merge")
    statuses = {item.status for item in group}
    if ArchitectureFactStatus.CONFLICTING in statuses:
        merged_status = ArchitectureFactStatus.CONFLICTING
    elif ArchitectureFactStatus.UNRESOLVED in statuses:
        merged_status = ArchitectureFactStatus.UNRESOLVED
    elif len(group) > 1:
        merged_status = ArchitectureFactStatus.SUPPORTED
    else:
        merged_status = first.status
    return replace(
        first,
        status=merged_status,
        evidence_ids=tuple(key for item in group for key in item.evidence_ids),
        source_ir_keys=tuple(key for item in group for key in item.source_ir_keys),
    )


__all__ = [
    "HistoricalIdentityReader",
    "HistoricalIdentityRecord",
    "IdentityResolutionService",
    "InitialPromotionRuleTable",
    "map_ir_evidence",
    "PromotionDecision",
]
