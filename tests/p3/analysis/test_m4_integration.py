"""M4 Batch 4 handoff and production-composition integration tests."""

import json
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.platform.analysis.application.handoff import AnalysisAttemptStore
from backend.platform.analysis.architecture.builder import ArchitectureBuilder
from backend.platform.analysis.architecture.handlers import (
    ArchitectureBuildStageHandler,
    IdentityResolutionStageHandler,
)
from backend.platform.analysis.architecture.identity import IdentityResolutionService
from backend.platform.analysis.architecture.model import (
    ArchitectureEntityKind,
    ArchitectureFactStatus,
    ArchitectureRelationshipKind,
)
from backend.platform.analysis.architecture.validator import (
    ArchitectureCapacityConfig,
    ArchitectureValidator,
)
from backend.platform.analysis.domain.analysis import AnalysisConfiguration
from backend.platform.analysis.domain.constants import AnalysisStageName
from backend.platform.analysis.domain.input import (
    AnalysisArtifact,
    AnalysisInput,
    ArtifactCatalog,
)
from backend.platform.analysis.inspection.detection import (
    _parse_compose_app_config,
    parse_safe_compose_services,
    parse_safe_kubernetes_workload,
    parse_safe_kubernetes_yaml,
)
from backend.platform.analysis.inspection.inventory import is_kubernetes_manifest_path
from backend.platform.analysis.inspection.service import RepositoryInspectionService
from backend.platform.analysis.ir.service import IRConstructionService
from backend.platform.config import Settings
from backend.platform.ingestion.domain.constants import ArtifactCategory, SupportLevel
from backend.platform.projects.infra.base import Base
from backend.worker.tasks import build_worker_registry
from tests.p3.analysis.test_m2_integration import (
    _InProcessExecutor,
    _input,
    _MemoryReader,
)
from tests.p3.analysis.test_m4_builder import _document, _evidence


def test_compose_build_context_is_separate_and_rejects_ambiguous_values():
    links, contexts = _parse_compose_app_config(
        "services:\n  api:\n    build: ./service\n" "  db:\n    image: postgres:16\n"
    )
    assert links == ()
    assert contexts == (("api", "./service"),)
    _, contexts = _parse_compose_app_config(
        "services:\n  api:\n    build: ./one\n    build: ./two\n"
    )
    assert contexts == ()
    _, contexts = _parse_compose_app_config(
        "services:\n  api:\n    build: https://user:secret@example.test/repo\n"
    )
    assert contexts == ()


def test_migration_only_configuration_does_not_invent_application_database():
    files = [
        (
            "service/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "service/app.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "service/migrations/env.py",
            b"from sqlalchemy import create_engine\n"
            b"engine = create_engine('postgresql://user:migration_only_secret@db/app')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    inspected, ir, architecture = _run_pipeline(files)
    assert "migration_only_secret" not in str((inspected, ir, architecture))
    assert not any(
        e.kind is ArchitectureEntityKind.DATABASE for e in architecture.entities
    )


def test_compose_discovery_is_literal_bounded_and_does_not_capture_secrets():
    content = (
        "services:\n  db:\n    image: postgres:16\n"
        "    environment:\n      PASSWORD: should_not_escape\n"
        "  unknown:\n    image: hostile.example/postgres:16\n"
        "  setup:\n    image: postgres:16\n    entrypoint: helper\n"
        "  built:\n    image: redis:7\n    build: .\n"
        "  inherited:\n    image: postgres:16\n    extends: base\n"
        "  ambiguous:\n    image: redis:7\n    image: postgres:16\n"
        "  repeated:\n    image: redis:7\n  repeated:\n    image: redis:7\n"
        "  dynamic:\n    image: ${PRIVATE_IMAGE}\n"
        "  invalid:\n    image: 'rabbitmq:3\"\n"
        "outside:\n  image: redis:7\n"
    )
    assert parse_safe_compose_services(content) == (("db", "postgresql"),)
    assert parse_safe_compose_services("services:\n\tdb:\n    image: postgres:16") == ()


def test_compose_official_image_aliases_and_digests_are_conservative():
    digest = "a" * 64
    content = (
        "services:\n"
        "  mysql-db:\n    image: docker.io/library/mysql:8\n"
        f"  maria-db:\n    image: 'library/mariadb@sha256:{digest}'\n"
        "  search:\n    image: elasticsearch:9\n"
        "  other:\n    image: registry.example/library/mysql:8\n"
        "  namespaced:\n    image: library/other/mysql:8\n"
        "  invalid-digest:\n    image: postgres@sha256:1234\n"
    )
    assert parse_safe_compose_services(content) == (
        ("maria-db", "mariadb"),
        ("mysql-db", "mysql"),
        ("search", "elasticsearch"),
    )
    assert not parse_safe_compose_services(
        "services:\n  db:\n    image: postgres:16\n"
        "services:\n  cache:\n    image: redis:7\n"
    )


def test_kubernetes_discovery_is_bounded_and_excludes_untrusted_overrides():
    workload = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": "storage"},
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "db",
                            "image": "docker.io/library/postgres:16",
                            "env": [{"name": "PASSWORD", "value": "do-not-store"}],
                        },
                        {
                            "name": "setup",
                            "image": "postgres:16",
                            "command": ["helper"],
                        },
                        {"name": "private", "image": "private.example/postgres:16"},
                    ],
                    "initContainers": [{"name": "init", "image": "redis:7"}],
                }
            }
        },
    }
    assert parse_safe_kubernetes_workload(json.dumps(workload)) == (
        ("storage/db", "postgresql"),
    )
    assert not parse_safe_kubernetes_workload('{"kind":"Pod","kind":"Pod"}')
    assert not parse_safe_kubernetes_workload(
        '{"kind":[],"apiVersion":"v1","metadata":{},"spec":{}}'
    )
    workload["spec"]["template"]["spec"]["containers"].append(
        {"name": "db", "image": "redis:7"}
    )
    assert not parse_safe_kubernetes_workload(json.dumps(workload))


def test_kubernetes_yaml_discovery_rejects_unsafe_or_ambiguous_documents():
    assert is_kubernetes_manifest_path("config/k8s/cache.yml")
    assert is_kubernetes_manifest_path("ops/deployment.yaml")
    assert not is_kubernetes_manifest_path("ops/settings.yaml")
    yaml_content = (
        "apiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: cache\n"
        "spec:\n  template:\n    spec:\n      containers:\n"
        "        - name: redis\n          image: redis:7\n"
        "          env:\n            - name: PASSWORD\n"
        "              value: test_secret\n"
        "---\napiVersion: v1\nkind: Pod\nmetadata:\n  name: graph\n"
        "spec:\n  containers:\n    - name: neo\n      image: neo4j:5\n"
    )
    assert parse_safe_kubernetes_yaml(yaml_content) == (
        ("cache/redis", "redis"),
        ("graph/neo", "neo4j"),
    )
    assert not parse_safe_kubernetes_yaml(yaml_content + "\n---\n" + yaml_content)
    assert not parse_safe_kubernetes_yaml(yaml_content + "\nextra: &ref value\n")
    assert not parse_safe_kubernetes_yaml("x: &v 1\ny: *v\n")
    assert not parse_safe_kubernetes_yaml(
        yaml_content + "\nextra: !!python/object:bad {}\n"
    )
    assert not parse_safe_kubernetes_yaml("kind: Pod\nkind: Pod\n")
    assert not parse_safe_kubernetes_yaml("x: " + "[" * 65 + "]" * 65)
    assert not parse_safe_kubernetes_yaml("---\nx: y\n" * 33)
    assert not parse_safe_kubernetes_yaml("x: " + "a" * (1024 * 1024))


def _multi_application_input() -> AnalysisInput:
    sources = (
        (
            "infra/kubernetes/cache.yaml",
            b"apiVersion: v1\nkind: Pod\nmetadata:\n  name: cache\n"
            b"spec:\n  containers:\n    - name: redis\n      image: redis:7\n"
            b"      env:\n        - name: PASSWORD\n          value: yaml_secret\n",
            ArtifactCategory.UNKNOWN_UNSUPPORTED,
            SupportLevel.PARTIAL,
        ),
        (
            "infra/k8s/postgres.json",
            b'{"apiVersion":"apps/v1","kind":"StatefulSet",'
            b'"metadata":{"name":"main-db"},"spec":{"template":{"spec":'
            b'{"containers":[{"name":"postgres","image":"postgres:16",'
            b'"env":[{"name":"TOKEN","value":"k8s_secret"}]}]}}}}',
            ArtifactCategory.INFRASTRUCTURE,
            SupportLevel.PARTIAL,
        ),
        (
            "compose.yml",
            b"services:\n  db:\n    image: postgres:16\n"
            b"    environment:\n      PASSWORD: example_secret\n"
            b"  broker:\n    image: rabbitmq:3\n"
            b"  graph:\n    image: neo4j:5\n"
            b"  search:\n    image: docker.elastic.co/elasticsearch/elasticsearch:9\n"
            b"  sql:\n    image: docker.io/library/mysql:8\n"
            b"  legacy:\n    image: library/mariadb:11\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "infra/search.compose.yml",
            b"services:\n  second-search:\n"
            b"    image: docker.elastic.co/elasticsearch/elasticsearch:9\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "requirements.txt",
            b"fastapi==0.115.0\nneo4j==5.26.0\nelasticsearch==9.5.1\nredis==5.0\nmysql==1.0\npsycopg==3.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/v1/users.py",
            (
                b"from fastapi import APIRouter\n"
                b"from backend.shared.database import make_client\n"
                b"from neo4j import GraphDatabase\n"
                b"driver_factory = GraphDatabase.driver\n"
                b"import redis\n"
                b"import redis as collision\n"
                b"import unrelated as collision\n"
                b"collision.client()\n"
                b"import pymongo\n"
                b"import importlib\n"
                b"client_module = importlib.import_module('elasticsearch')\n"
                b"client_factory = client_module.Elasticsearch\n"
                b"router = APIRouter()\n"
                b"status_codes = {}\n"
                b"status_codes.get('ok')\n"
                b"@router.get('/users')\n"
                b"def list_users(): return []\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/shared/database.py",
            b"import psycopg\nmake_client = psycopg.connect\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/services/users.service.py",
            b"class UserService:\n    def list_users(self): return []\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "tests/test_fastapi_routes.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/tests/test_client.py",
            b"import mysql\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django/requirements.txt",
            b"Django==5.0\npymongo==4.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/django/manage.py",
            b"import django\n\ndef main():\n    django.setup()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django/settings.py",
            b"DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', "
            b"'PASSWORD': 'db_config_secret'}}\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django/other_database.py",
            b"from sqlalchemy import create_engine\n"
            b"engine = create_engine('postgresql://user:third_secret@host/db')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/database.py",
            b"from sqlalchemy import create_engine\n"
            b"engine = create_engine('postgresql://user:sql_config_secret@host/db')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/dynamic_database.py",
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"engine = create_engine(make_url(secret_value).set("
            b"drivername='postgresql+psycopg'))\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/other_database.py",
            b"from sqlalchemy import create_engine\n"
            b"a = create_engine('postgresql+psycopg://other:second_secret@host:5432/db')\n"
            b"b = create_engine('postgresql://other:second_secret@host/otherdb')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/migrations/env.py",
            b"from sqlalchemy import create_engine\n"
            b"engine = create_engine('postgresql://migration:migration_secret@host/db')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/migrations/other.py",
            b"from sqlalchemy import create_engine\n"
            b"engine = create_engine('postgresql://user:other_secret@elsewhere/other')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/workers/celery_worker.py",
            b"from celery import Celery\n"
            b"app = Celery('tasks', broker='amqp://user:celery_secret@host/v')\n"
            b"class CeleryWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/config.py",
            b"from pydantic_settings import BaseSettings\n"
            b"class Settings(BaseSettings):\n"
            b"    broker_url: str = 'amqp://user:settings_secret@host/v'\n"
            b"def get_settings(): return Settings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/workers/settings_worker.py",
            b"from celery import Celery\n"
            b"from backend.api.config import get_settings\n"
            b"settings = get_settings()\n"
            b"app = Celery('tasks', broker=settings.broker_url)\n"
            b"class SettingsWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/workers/unmatched_worker.py",
            b"from celery import Celery\n"
            b"from backend.api.other import get_settings\n"
            b"settings = get_settings()\n"
            b"app = Celery('tasks', broker=settings.broker_url)\n"
            b"class UnmatchedWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/package.json",
            (
                b'{"dependencies":{"express":"^5.0.0",'
                b'"@elastic/elasticsearch":"^9.0.0"}}'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/express/src/app.js",
            (
                b'import express from "express";\n'
                b'import { Client } from "@elastic/elasticsearch";\n'
                b'import docsRoutes from "./routes/docs.routes.js";\n'
                b'import searchRoutes from "./routes/search.routes.js";\n'
                b"const app = express();\n"
                b"const search = new Client();\n"
                b'app.get("/documents", listDocuments);\n'
                b'app.use("/api/documents", docsRoutes);\n'
                b'app.use("/api/search", searchRoutes);\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/routes/docs.routes.js",
            (
                b'import express from "express";\n'
                b'import { listDocuments } from "../controllers/'
                b'documents.controller.js";\n'
                b"const router = express.Router();\n"
                b'router.get("/", listDocuments);\n'
                b"export default router;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/controllers/documents.controller.js",
            (
                b'import { listStoredDocuments } from "../services/'
                b'documents.service.js";\n'
                b"export function listDocuments(req, res) {\n"
                b"  return res.json(listStoredDocuments());\n"
                b"}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/services/documents.service.js",
            (
                b'import { findDocuments } from "../repositories/'
                b'documents.repository.js";\n'
                b"export function listStoredDocuments() { return findDocuments(); }\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/repositories/documents.repository.js",
            b"export function findDocuments() { return []; }\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/routes/search.routes.js",
            (
                b'import express from "express";\n'
                b"const router = express.Router();\n"
                b'router.get("/", searchDocuments);\n'
                b"export default router;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "frontend/package.json",
            b'{"dependencies":{"react":"^19.0.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "frontend/src/App.jsx",
            (
                b'import React from "react";\n'
                b'import Dashboard from "./Dashboard";\n'
                b'import authFetch from "./authFetch";\n'
                b'import Missing from "./Missing.jsx";\n'
                b"export default function App() {\n"
                b"  authFetch();\n"
                b"  return <Dashboard />;\n"
                b"}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "frontend/src/authFetch.js",
            b"export default function authFetch() { return fetch('/api'); }\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "frontend/src/Dashboard.jsx",
            (
                b'import React from "react";\n'
                b"export default function Dashboard() { return <main />; }\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    )
    revision_id = uuid4()
    artifacts: list[AnalysisArtifact] = []
    content = {}
    for path, value, category, support in sources:
        artifact = AnalysisArtifact(
            id=uuid4(),
            revision_id=revision_id,
            path=path,
            size_bytes=len(value),
            content_hash=f"sha256:{path}",
            category=category,
            support_level=support,
        )
        artifacts.append(artifact)
        content[artifact.id] = value
    return AnalysisInput(
        analysis_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        snapshot_id=revision_id,
        revision_identifier="multi-app",
        source_hash="sha256:multi-app",
        total_files=len(artifacts),
        total_bytes=sum(item.size_bytes for item in artifacts),
        effective_configuration=AnalysisConfiguration(),
        artifact_catalog=ArtifactCatalog(tuple(artifacts)),
        content_reader=_MemoryReader(content),
    )


def test_attempt_store_preserves_immutable_resolved_handoff() -> None:
    source = _document(entities=(), evidence=(_evidence("framework"),))
    store = AnalysisAttemptStore(identity_service=IdentityResolutionService())
    resolved = IdentityResolutionService().resolve(source)

    store.write_resolved_architecture_result(
        source.analysis_id, source.analysis_id, resolved
    )
    assert (
        store.read_resolved_architecture_result(
            source.analysis_id, source.analysis_id, analysis_input=None
        )
        == resolved
    )
    store.release(source.analysis_id, source.analysis_id)


def test_session_bound_worker_registry_registers_real_m4_handlers() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        registry, _ = build_worker_registry(session, Settings())

        identity = registry.get(AnalysisStageName.IDENTITY_RESOLUTION.value)
        build = registry.get(AnalysisStageName.ARCHITECTURE_BUILD.value)
        assert isinstance(identity, IdentityResolutionStageHandler)
        assert isinstance(build, ArchitectureBuildStageHandler)
        assert build.requires_published_architecture is True
    engine.dispose()


def test_real_fastapi_route_promotes_to_architecture_endpoint() -> None:
    analysis_input = _input()
    inspected = RepositoryInspectionService(  # type: ignore[arg-type]
        parser_executor=_InProcessExecutor()
    ).inspect(
        analysis_input,
        configuration_fingerprint="f" * 64,
    )
    ir_document = IRConstructionService().construct(inspected.result)

    architecture = (
        ArchitectureBuilder(ArchitectureValidator(ArchitectureCapacityConfig()))
        .build(ir_document, uuid4())
        .document
    )

    endpoint = next(
        entity
        for entity in architecture.entities
        if entity.kind is ArchitectureEntityKind.ENDPOINT
    )
    assert endpoint.name == "GET /secret"
    assert endpoint.metadata["method"] == "GET"
    assert endpoint.metadata["path"] == "/secret"


def test_multi_application_pipeline_preserves_architecture_structure() -> None:
    analysis_input = _multi_application_input()
    inspected = RepositoryInspectionService(  # type: ignore[arg-type]
        parser_executor=_InProcessExecutor()
    ).inspect(
        analysis_input,
        configuration_fingerprint="f" * 64,
    )
    ir_document = IRConstructionService().construct(inspected.result)
    assert "k8s_secret" not in str(inspected.result)
    assert "k8s_secret" not in str(ir_document)
    assert "yaml_secret" not in str(inspected.result)
    assert "yaml_secret" not in str(ir_document)
    assert "db_config_secret" not in str(inspected.result)
    assert "sql_config_secret" not in str(inspected.result)
    assert "celery_secret" not in str(inspected.result)
    assert "settings_secret" not in str(inspected.result)
    assert "db_config_secret" not in str(ir_document)
    assert "sql_config_secret" not in str(ir_document)
    assert "celery_secret" not in str(ir_document)
    assert "settings_secret" not in str(ir_document)
    assert "second_secret" not in str(inspected.result)
    assert "second_secret" not in str(ir_document)
    assert "third_secret" not in str(ir_document)
    assert "migration_secret" not in str((inspected.result, ir_document))
    assert "other_secret" not in str((inspected.result, ir_document))

    architecture = (
        ArchitectureBuilder(ArchitectureValidator(ArchitectureCapacityConfig()))
        .build(ir_document, uuid4())
        .document
    )

    assert any(
        evidence.path == "backend/api/tests/test_client.py"
        and evidence.source_record_type == "import_fact"
        and evidence.metadata.get("source_module") == "mysql"
        for evidence in ir_document.evidence
    )

    applications = {
        entity.name: entity
        for entity in architecture.entities
        if entity.kind
        in {
            ArchitectureEntityKind.APPLICATION,
            ArchitectureEntityKind.FRONTEND_APPLICATION,
        }
    }
    assert applications.keys() >= {
        "django application",
        "express application",
        "fastapi application",
        "react application",
    }
    assert any(
        entity.kind is ArchitectureEntityKind.MODULE and entity.name == "app.js"
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.COMPONENT and entity.name == "App"
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.ENDPOINT
        and entity.metadata.get("path") == "/documents"
        for entity in architecture.entities
    )
    assert {
        entity.metadata.get("path")
        for entity in architecture.entities
        if entity.kind is ArchitectureEntityKind.ENDPOINT
    } >= {"/api/documents/", "/api/search/"}
    assert any(
        entity.kind is ArchitectureEntityKind.DATABASE
        and entity.name == "Elasticsearch"
        for entity in architecture.entities
    )
    # A dependency declared only in a sibling application cannot corroborate
    # an import in this application.
    assert not any(
        entity.kind is ArchitectureEntityKind.DATABASE
        and entity.metadata.get("database_engine") == "mongodb"
        for entity in architecture.entities
    )
    assert not any(
        entity.metadata.get("database_engine") == "mysql"
        and entity.metadata.get("usage_evidence") is True
        for entity in architecture.entities
    )
    neo4j = next(
        entity
        for entity in architecture.entities
        if entity.kind is ArchitectureEntityKind.DATABASE
        and entity.name == "Neo4j"
        and entity.metadata.get("usage_evidence") is True
    )
    assert neo4j.metadata["database_engine"] == "neo4j"
    assert neo4j.metadata["usage_evidence"] is True
    assert len(neo4j.evidence_ids) >= 2
    app_dependencies = [
        relation
        for relation in architecture.relationships
        if "m4.relationship.application_database_evidence.v1"
        in relation.metadata.get("transformation_rule_ids", ())
    ]
    assert any(
        relation.target_logical_id == neo4j.logical_id
        and relation.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and relation.status is ArchitectureFactStatus.INFERRED
        and relation.evidence_ids
        for relation in app_dependencies
    )
    neo4j_edge = next(
        relation
        for relation in app_dependencies
        if relation.target_logical_id == neo4j.logical_id
    )
    evidence_by_id = {item.logical_id: item for item in architecture.evidence}
    shared_postgres = next(
        item
        for item in architecture.entities
        if item.metadata.get("database_engine") == "postgresql"
        and item.metadata.get("dependency_name") == "psycopg"
    )
    shared_edge = next(
        relation
        for relation in app_dependencies
        if relation.target_logical_id == shared_postgres.logical_id
    )
    assert any(
        evidence_by_id[key].path == "backend/api/v1/users.py"
        and evidence_by_id[key].metadata.get("source_module")
        == "backend.shared.database"
        for key in shared_edge.evidence_ids
    )
    assert any(
        evidence_by_id[key].path == "backend/shared/database.py"
        and evidence_by_id[key].source_record_type == "reference_fact"
        for key in shared_edge.evidence_ids
    )
    assert any(
        evidence_by_id[key].source_record_type == "reference_fact"
        for key in neo4j_edge.evidence_ids
    )
    unused_redis_ids = {
        entity.logical_id
        for entity in architecture.entities
        if entity.metadata.get("database_engine") == "redis"
    }
    assert unused_redis_ids
    assert not any(r.target_logical_id in unused_redis_ids for r in app_dependencies)
    search = next(
        entity
        for entity in architecture.entities
        if entity.metadata.get("database_engine") == "elasticsearch"
        and entity.metadata.get("client_reference_evidence") is True
    )
    assert any(r.target_logical_id == search.logical_id for r in app_dependencies)
    entities_by_id = {item.logical_id: item for item in architecture.entities}
    assert all(
        entities_by_id[relation.source_logical_id].metadata.get("application_namespace")
        == entities_by_id[relation.target_logical_id].metadata.get(
            "application_namespace"
        )
        or entities_by_id[relation.source_logical_id].metadata.get(
            "application_namespace"
        )
        in (
            entities_by_id[relation.target_logical_id].metadata.get(
                "application_namespaces"
            )
            or ()
        )
        for relation in app_dependencies
    )
    assert any(
        entity.kind is ArchitectureEntityKind.DATABASE
        and entity.metadata.get("database_engine") == "redis"
        and entity.metadata.get("usage_evidence") is True
        for entity in architecture.entities
    )
    declared = {
        entity.metadata.get("infrastructure_technology"): entity
        for entity in architecture.entities
        if entity.metadata.get("evidence_basis") == "deployment_declared"
    }
    assert declared.keys() >= {
        "postgresql",
        "rabbitmq",
        "neo4j",
        "elasticsearch",
        "mysql",
        "mariadb",
    }
    assert declared["rabbitmq"].kind is ArchitectureEntityKind.MESSAGE_BROKER
    configured_broker = next(
        item
        for item in architecture.entities
        if item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.celery_broker_configuration.v1"
    )
    assert configured_broker.metadata["broker_protocol"] == "amqp"
    assert any(
        r.target_logical_id == configured_broker.logical_id
        and r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.status is ArchitectureFactStatus.INFERRED
        for r in architecture.relationships
    )
    settings_broker = next(
        item
        for item in architecture.entities
        if item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.celery_settings_default.v1"
    )
    assert settings_broker.metadata["environment_can_override"] is True
    assert len(settings_broker.evidence_ids) == 2
    assert (
        sum(
            item.metadata.get("promotion_rule_id")
            == "m4.infrastructure.celery_settings_default.v1"
            for item in architecture.entities
        )
        == 1
    )
    assert any(
        r.target_logical_id == settings_broker.logical_id
        and r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.status is ArchitectureFactStatus.INFERRED
        for r in architecture.relationships
    )
    declared_ids = {
        item.logical_id
        for item in architecture.entities
        if item.metadata.get("evidence_basis") == "deployment_declared"
    }
    assert all(r.target_logical_id not in declared_ids for r in app_dependencies)
    assert any(
        item.metadata.get("evidence_basis") == "application_configured"
        and item.metadata.get("infrastructure_technology") == "postgresql"
        and item.metadata.get("configuration_alias") == "default"
        and item.metadata.get("runtime_observed") is False
        for item in architecture.entities
    )
    assert any(
        item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.sqlalchemy_database_configuration.v1"
        and item.metadata.get("infrastructure_technology") == "postgresql"
        and item.metadata.get("runtime_observed") is False
        for item in architecture.entities
    )
    assert (
        sum(
            item.metadata.get("promotion_rule_id")
            == "m4.infrastructure.sqlalchemy_database_configuration.v1"
            for item in architecture.entities
        )
        >= 2
    )
    sqlalchemy_ids = {
        item.logical_id
        for item in architecture.entities
        if item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.sqlalchemy_database_configuration.v1"
        and item.metadata.get("application_namespace")
    }
    assert sqlalchemy_ids
    assert sqlalchemy_ids <= {
        relation.target_logical_id for relation in app_dependencies
    }
    endpoint_databases = [
        entity
        for entity in architecture.entities
        if entity.metadata.get("identity_basis") == "matching_literal_endpoint"
    ]
    assert len(endpoint_databases) == 2
    by_evidence_paths = [
        {evidence_by_id[key].path for key in item.evidence_ids}
        for item in endpoint_databases
    ]
    assert {
        "backend/api/database.py",
        "backend/api/other_database.py",
        "backend/api/migrations/env.py",
        "backend/django/other_database.py",
    } in by_evidence_paths
    shared_endpoint = next(
        item
        for item in endpoint_databases
        if item.metadata.get("shared_across_applications") is True
    )
    assert set(shared_endpoint.metadata.get("application_namespaces", ())) == {
        "root:django",
        "root:fastapi",
    }
    shared_endpoint_edges = [
        r for r in app_dependencies if r.target_logical_id == shared_endpoint.logical_id
    ]
    assert len(shared_endpoint_edges) == 2
    assert "second_secret" not in str(architecture)
    assert "third_secret" not in str(architecture)
    assert "migration_secret" not in str(architecture)
    assert "other_secret" not in str(architecture)
    assert not any(
        evidence_by_id[key].path == "backend/api/migrations/other.py"
        for item in endpoint_databases
        for key in item.evidence_ids
    )
    configured_postgres = next(
        item
        for item in architecture.entities
        if item.metadata.get("configuration_alias") == "default"
        and item.metadata.get("infrastructure_technology") == "postgresql"
    )
    assert any(
        relation.target_logical_id == configured_postgres.logical_id
        and relation.evidence_ids
        for relation in app_dependencies
    )
    assert declared["mysql"].kind is ArchitectureEntityKind.DATABASE
    assert declared["mariadb"].kind is ArchitectureEntityKind.DATABASE
    assert any(
        item.metadata.get("deployment_service") == "main-db/postgres"
        and item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.kubernetes_declaration.v1"
        and item.metadata.get("runtime_observed") is False
        for item in architecture.entities
    )
    assert any(
        item.metadata.get("deployment_service") == "cache/redis"
        and item.metadata.get("promotion_rule_id")
        == "m4.infrastructure.kubernetes_declaration.v1"
        for item in architecture.entities
    )
    assert "k8s_secret" not in str(architecture)
    assert "yaml_secret" not in str(architecture)
    assert "db_config_secret" not in str(architecture)
    assert "sql_config_secret" not in str(architecture)
    assert "celery_secret" not in str(architecture)
    assert "settings_secret" not in str(architecture)
    assert any(
        entity.metadata.get("deployment_service") == "second-search"
        for entity in architecture.entities
    )
    assert all(item.metadata["runtime_observed"] is False for item in declared.values())
    assert "example_secret" not in str(
        [dict(item.metadata) for item in declared.values()]
    )
    assert any(
        entity.kind is ArchitectureEntityKind.DATABASE
        and entity.name == "Elasticsearch"
        and entity.metadata.get("application_namespace")
        == neo4j.metadata.get("application_namespace")
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.CONTROLLER
        and entity.name == "Documents Controller"
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.SERVICE
        and entity.name == "Documents Service"
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.CONTROLLER
        and entity.name == "Users Controller"
        and entity.metadata.get("framework") == "fastapi"
        for entity in architecture.entities
    )
    assert any(
        entity.kind is ArchitectureEntityKind.SERVICE
        and entity.name == "Users Service"
        and entity.metadata.get("framework") == "fastapi"
        for entity in architecture.entities
    )
    fastapi_endpoints = [
        entity
        for entity in architecture.entities
        if entity.kind is ArchitectureEntityKind.ENDPOINT
        and entity.metadata.get("framework") == "fastapi"
    ]
    assert [entity.name for entity in fastapi_endpoints] == ["GET /users"]
    assert any(
        entity.kind is ArchitectureEntityKind.DATA_REPOSITORY
        and entity.name == "Documents Repository"
        for entity in architecture.entities
    )
    assert architecture.relationships
    assert {relationship.kind for relationship in architecture.relationships} >= {
        ArchitectureRelationshipKind.CALLS,
        ArchitectureRelationshipKind.CONTAINS,
        ArchitectureRelationshipKind.EXPOSES,
        ArchitectureRelationshipKind.IMPORTS,
        ArchitectureRelationshipKind.ROUTES_TO,
    }
    assert {
        unresolved.target_descriptor
        for unresolved in architecture.unresolved_relationships
    } == {"./Missing.jsx"}
    assert architecture.conflicts == ()
    assert len(architecture.evidence) > len(applications)
    assert architecture.completeness.source_entities > len(applications)
    assert architecture.completeness.architecture_entities > len(applications)


def _run_pipeline(
    files: list[tuple[str, bytes, ArtifactCategory, SupportLevel]],
    *,
    project_id: UUID | None = None,
    repository_id: UUID | None = None,
    snapshot_id: UUID | None = None,
):
    pid = project_id or uuid4()
    rid = repository_id or uuid4()
    sid = snapshot_id or uuid4()
    aid = uuid4()
    entries = []
    contents: dict[UUID, bytes] = {}
    for path, content, category, support in files:
        art_id = uuid4()
        contents[art_id] = content
        entries.append(
            AnalysisArtifact(
                id=art_id,
                revision_id=sid,
                path=path,
                size_bytes=len(content),
                content_hash=f"sha256:{path}",
                category=category,
                support_level=support,
            )
        )
    analysis_input = AnalysisInput(
        analysis_id=aid,
        project_id=pid,
        repository_id=rid,
        snapshot_id=sid,
        revision_identifier="synthetic",
        source_hash="sha256:synthetic",
        total_files=len(entries),
        total_bytes=sum(item.size_bytes for item in entries),
        effective_configuration=AnalysisConfiguration(),
        artifact_catalog=ArtifactCatalog(tuple(entries)),
        content_reader=_MemoryReader(contents),
    )
    inspected = RepositoryInspectionService(  # type: ignore[arg-type]
        parser_executor=_InProcessExecutor()
    ).inspect(analysis_input, configuration_fingerprint="f" * 64)
    ir_document = IRConstructionService().construct(inspected.result)
    architecture = (
        ArchitectureBuilder(ArchitectureValidator(ArchitectureCapacityConfig()))
        .build(ir_document, uuid4())
        .document
    )
    return inspected.result, ir_document, architecture


def test_compose_configuration_shared_and_distinct_databases_pipeline() -> None:
    files = [
        (
            "infra/compose.yml",
            b"services:\n"
            b"  orders-db:\n"
            b"    image: postgres:16\n"
            b"    container_name: orders-pg\n"
            b"    environment:\n"
            b"      POSTGRES_DB: orders\n"
            b"      POSTGRES_PASSWORD: compose_db_secret\n"
            b"    networks:\n"
            b"      backend:\n"
            b"        aliases:\n"
            b"          - primary-orders-db\n"
            b"  shared-host:\n"
            b"    image: postgres:16\n"
            b"  analytics-pg:\n"
            b"    image: postgres:16\n"
            b"    environment:\n"
            b"      POSTGRES_DB: analytics\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "services/orders/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "services/orders/app.py",
            b"from fastapi import FastAPI\n"
            b"from sqlalchemy import create_engine\n"
            b"app = FastAPI()\n"
            b"e1 = create_engine('postgresql://u1:orders_secret@orders-pg:5432/orders')\n"
            b"e2 = create_engine('postgresql://u2:shared_secret_a@shared-host:5432/events')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "services/billing/requirements.txt",
            b"flask==3.0.0\nsqlalchemy==2.0.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "services/billing/app.py",
            b"from flask import Flask\n"
            b"from sqlalchemy import create_engine\n"
            b"app = Flask(__name__)\n"
            b"e1 = create_engine('postgresql://u3:billing_secret@primary-orders-db:5432/orders')\n"
            b"e2 = create_engine('postgresql://u4:shared_secret_b@shared-host:5432/metrics')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    inspected, ir_doc, arch = _run_pipeline(files)
    for secret in (
        "compose_db_secret",
        "orders_secret",
        "shared_secret_a",
        "billing_secret",
        "shared_secret_b",
    ):
        assert secret not in str(inspected)
        assert secret not in str(ir_doc)
        assert secret not in str(arch)

    pg_entities = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "postgresql"
    ]
    # 1) orders-db (matched by container_name & network alias across both apps)
    # 2) shared-host/events (orders)
    # 3) shared-host/metrics (billing)
    # 4) shared-host (declared server, not merged with multiple distinct DBs)
    # 5) analytics-pg (declared, unmatched)
    assert len(pg_entities) == 5

    orders_db = next(
        e for e in pg_entities if e.metadata.get("deployment_service") == "orders-db"
    )
    assert (
        orders_db.metadata.get("identity_basis") == "configuration_to_deployment_match"
    )
    assert orders_db.metadata.get("shared_across_applications") is True
    assert len(orders_db.metadata.get("application_namespaces", ())) == 2
    ev_by_id = {ev.logical_id: ev for ev in arch.evidence}
    orders_ev_paths = {ev_by_id[eid].path for eid in orders_db.evidence_ids}
    assert orders_ev_paths == {
        "infra/compose.yml",
        "services/billing/app.py",
        "services/orders/app.py",
    }
    orders_edges = [
        r
        for r in arch.relationships
        if r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.target_logical_id == orders_db.logical_id
    ]
    assert len(orders_edges) == 2
    edge_paths = {
        tuple(sorted(ev_by_id[eid].path for eid in edge.evidence_ids))
        for edge in orders_edges
    }
    assert edge_paths == {
        ("services/billing/app.py",),
        ("services/orders/app.py",),
    }


def test_neo4j_consolidation_and_unused_import_pipeline() -> None:
    files = [
        (
            "compose.yml",
            b"services:\n"
            b"  neo4j:\n"
            b"    image: neo4j:5.26\n"
            b"    environment:\n"
            b"      NEO4J_AUTH: neo4j/compose_neo_secret\n"
            b"  neo4j-archive:\n"
            b"    image: neo4j:5.26\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/requirements.txt",
            b"fastapi==0.115.0\nneo4j==5.26.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/config.py",
            b"from pydantic_settings import BaseSettings\n"
            b"class Settings(BaseSettings):\n"
            b"    neo4j_uri: str = 'bolt://neo4j:7687'\n"
            b"def get_settings(): return Settings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/graph.py",
            b"from fastapi import FastAPI\n"
            b"from neo4j import GraphDatabase\n"
            b"from backend.api.config import Settings\n"
            b"app = FastAPI()\n"
            b"def connect(settings: Settings):\n"
            b"    return GraphDatabase.driver("
            b"settings.neo4j_uri, auth=('u', 'neo_pwd_secret'))\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/unused/requirements.txt",
            b"flask==3.0.0\nneo4j==5.26.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/unused/app.py",
            b"from flask import Flask\n"
            b"from neo4j import GraphDatabase\n"
            b"app = Flask(__name__)\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    inspected, ir_doc, arch = _run_pipeline(files)
    for secret in ("compose_neo_secret", "neo_pwd_secret"):
        assert secret not in str(inspected)
        assert secret not in str(ir_doc)
        assert secret not in str(arch)

    neo4j_entities = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and (
            e.metadata.get("infrastructure_technology") == "neo4j"
            or e.metadata.get("database_engine") == "neo4j"
        )
    ]
    # Consolidated primary neo4j + separate neo4j-archive + unused manifest/import
    primary_neo4j = next(
        e for e in neo4j_entities if e.metadata.get("deployment_service") == "neo4j"
    )
    assert (
        primary_neo4j.metadata.get("identity_basis")
        == "configuration_to_deployment_match"
    )
    assert primary_neo4j.metadata.get("client_reference_evidence") is True
    ev_by_id = {ev.logical_id: ev for ev in arch.evidence}
    primary_paths = {ev_by_id[eid].path for eid in primary_neo4j.evidence_ids}
    assert primary_paths == {
        "backend/api/config.py",
        "backend/api/graph.py",
        "backend/api/requirements.txt",
        "compose.yml",
    }
    archive_neo4j = next(
        e
        for e in neo4j_entities
        if e.metadata.get("deployment_service") == "neo4j-archive"
    )
    assert archive_neo4j.logical_id != primary_neo4j.logical_id

    # Only backend/api has an application_database_evidence DEPENDS_ON edge to
    # primary_neo4j; backend/unused must NOT!
    neo4j_edges = [
        r
        for r in arch.relationships
        if r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and "m4.relationship.application_database_evidence.v1"
        in r.metadata.get("transformation_rule_ids", ())
        and r.target_logical_id in {e.logical_id for e in neo4j_entities}
    ]
    assert len(neo4j_edges) == 1
    assert neo4j_edges[0].target_logical_id == primary_neo4j.logical_id


def test_rabbitmq_celery_resolution_and_ambiguity_pipeline() -> None:
    files = [
        (
            "compose.yml",
            b"services:\n"
            b"  rabbitmq:\n"
            b"    image: rabbitmq:3.13-management\n"
            b"    container_name: shared-mq\n"
            b"  mq-a:\n"
            b"    image: rabbitmq:3.13\n"
            b"    networks:\n"
            b"      net:\n"
            b"        aliases:\n"
            b"          - ambiguous-broker\n"
            b"  mq-b:\n"
            b"    image: rabbitmq:3.13\n"
            b"    networks:\n"
            b"      net:\n"
            b"        aliases:\n"
            b"          - ambiguous-broker\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "services/jobs/requirements.txt",
            b"fastapi==0.115.0\ncelery==5.4.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "services/jobs/app.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "services/jobs/config.py",
            b"from pydantic_settings import BaseSettings\n"
            b"class Settings(BaseSettings):\n"
            b"    broker_url: str = 'amqp://guest:mq_secret_1@shared-mq:5672//'\n"
            b"    local_url: str = 'amqp://guest:mq_secret_2@localhost:5672//'\n"
            b"def get_settings(): return Settings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "services/jobs/worker_matched.py",
            b"from celery import Celery\n"
            b"from services.jobs.config import get_settings\n"
            b"s = get_settings()\n"
            b"app = Celery('jobs', broker=s.broker_url)\n"
            b"class MatchedWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "services/jobs/worker_local.py",
            b"from celery import Celery\n"
            b"from services.jobs.config import get_settings\n"
            b"s = get_settings()\n"
            b"app = Celery('local', broker=s.local_url)\n"
            b"class LocalWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "services/jobs/worker_ambiguous.py",
            b"from celery import Celery\n"
            b"app = Celery('ambig', broker='amqp://u:mq_secret_3@ambiguous-broker:5672//')\n"
            b"class AmbiguousWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    inspected, ir_doc, arch = _run_pipeline(files)
    for secret in ("mq_secret_1", "mq_secret_2", "mq_secret_3"):
        assert secret not in str(inspected)
        assert secret not in str(ir_doc)
        assert secret not in str(arch)

    brokers = [
        e for e in arch.entities if e.kind is ArchitectureEntityKind.MESSAGE_BROKER
    ]
    matched = next(
        b for b in brokers if b.metadata.get("deployment_service") == "rabbitmq"
    )
    assert matched.metadata.get("identity_basis") == "configuration_to_deployment_match"
    assert matched.metadata.get("broker_protocol") == "amqp"

    local_broker = next(
        b
        for b in brokers
        if b.metadata.get("evidence_basis") == "source_configuration_default"
    )
    assert "RabbitMQ" not in local_broker.name
    assert local_broker.metadata.get("identity_resolution_status") == "unresolved"

    ambiguous = next(
        b
        for b in brokers
        if b.metadata.get("identity_resolution_status") == "ambiguous_deployment_match"
    )
    assert ambiguous.status is ArchitectureFactStatus.UNRESOLVED
    assert "RabbitMQ" not in ambiguous.name

    worker_edges = [
        r
        for r in arch.relationships
        if "m4.relationship.celery_broker_configuration.v1"
        in r.metadata.get("transformation_rule_ids", ())
    ]
    assert {r.target_logical_id for r in worker_edges} == {
        matched.logical_id,
        local_broker.logical_id,
        ambiguous.logical_id,
    }


def test_project_snapshot_isolation_and_determinism() -> None:
    files = [
        (
            "compose.yml",
            b"services:\n  postgres:\n    image: postgres:16\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/db.py",
            b"from fastapi import FastAPI\n"
            b"from sqlalchemy import create_engine\n"
            b"app = FastAPI()\n"
            b"engine = create_engine('postgresql://u:p@postgres:5432/appdb')\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    p1, r1, s1 = uuid4(), uuid4(), uuid4()
    p2, r2, s2 = uuid4(), uuid4(), uuid4()
    _, _, arch1a = _run_pipeline(files, project_id=p1, repository_id=r1, snapshot_id=s1)
    _, _, arch1b = _run_pipeline(files, project_id=p1, repository_id=r1, snapshot_id=s1)
    _, _, arch1_reordered = _run_pipeline(
        list(reversed(files)), project_id=p1, repository_id=r1, snapshot_id=s1
    )
    _, _, arch2 = _run_pipeline(files, project_id=p2, repository_id=r2, snapshot_id=s2)

    assert [e.logical_id for e in arch1a.entities] == [
        e.logical_id for e in arch1b.entities
    ]
    assert [e.logical_id for e in arch1a.entities] == [
        e.logical_id for e in arch1_reordered.entities
    ]
    assert [r.logical_id for r in arch1a.relationships] == [
        r.logical_id for r in arch1_reordered.relationships
    ]
    assert {e.logical_id for e in arch1a.entities}.isdisjoint(
        {e.logical_id for e in arch2.entities}
    )


def _build_diagram_from_arch(arch, template_value: str):
    from backend.platform.delivery.contracts import DiagramTemplate
    from backend.platform.diagrams.builders import BUILDERS
    from backend.platform.diagrams.configuration import DiagramLimits
    from backend.platform.diagrams.contracts import (
        CanonicalDiagramScope,
        CompletenessSnapshot,
        EntityRef,
        EvidenceProvenance,
        EvidenceRef,
        RelationshipRef,
    )
    from backend.platform.diagrams.query import (
        DiagramInput,
        SourceEntity,
        SourceRelationship,
    )

    tpl = DiagramTemplate(template_value)
    scope = CanonicalDiagramScope(
        project_id=arch.project_id,
        repository_id=arch.repository_id,
        analysis_id=arch.analysis_id,
        snapshot_id=arch.snapshot_id,
        architecture_version_id=arch.architecture_version_id,
        sequence_number=1,
        canonical_digest=arch.content_digest,
        architecture_schema_version="1.0.0",
        ir_schema_version="1.0.0",
    )
    ent_refs = {
        e.logical_id: EntityRef(
            record_type="entity",
            id=uuid4(),
            logical_id=e.logical_id,
        )
        for e in arch.entities
    }
    ev_refs = {
        ev.logical_id: EvidenceRef(
            record_type="evidence",
            id=uuid4(),
            logical_id=ev.logical_id,
        )
        for ev in arch.evidence
    }
    s_entities = tuple(
        SourceEntity(
            record=ent_refs[e.logical_id],
            kind=e.kind,
            name=e.name,
            namespace=e.namespace,
            status=e.status,
            evidence_ids=tuple(e.evidence_ids),
        )
        for e in arch.entities
    )
    s_rels = tuple(
        SourceRelationship(
            record=RelationshipRef(
                record_type="relationship",
                id=uuid4(),
                logical_id=r.logical_id,
            ),
            kind=r.kind,
            source_logical_id=r.source_logical_id,
            target_logical_id=r.target_logical_id,
            status=r.status,
            evidence_ids=tuple(r.evidence_ids),
        )
        for r in arch.relationships
    )
    s_ev = tuple(
        EvidenceProvenance(
            record=ev_refs[ev.logical_id],
            artifact_id=ev.artifact_id,
            path=ev.path,
            source_record_type=ev.source_record_type,
            producer_id="test",
            producer_version="1.0.0",
            source_fact_key=ev.source_fact_key,
            source_range=None,
            strength=ev.strength,
            polarity=ev.polarity,
        )
        for ev in arch.evidence
    )
    comp = CompletenessSnapshot(
        total_inventory_artifacts=arch.completeness.total_inventory_artifacts,
        analyzed_artifacts=arch.completeness.analyzed_artifacts,
        failed_artifacts=arch.completeness.failed_artifacts,
        total_syntax_documents=arch.completeness.total_syntax_documents,
        total_syntax_facts=arch.completeness.total_syntax_facts,
        source_entities=len(s_entities),
        source_relationships=len(s_rels),
        source_unresolved_references=0,
        source_conflicts=0,
        architecture_entities=len(s_entities),
        architecture_relationships=len(s_rels),
        architecture_unresolved_relationships=0,
        architecture_conflicts=0,
        is_partial=False,
    )
    data = DiagramInput(
        scope=scope,
        completeness=comp,
        entities=s_entities,
        relationships=s_rels,
        unresolved=(),
        conflicts=(),
        evidence=s_ev,
        evidence_total=len(s_ev),
    )
    return BUILDERS[tpl].build(data, DiagramLimits()).spec


def test_system_overview_aggregates_module_infra_and_preserves_evidence() -> None:
    files = [
        (
            "backend/express/package.json",
            b'{"dependencies":{"express":"^5.0.0",'
            b'"@elastic/elasticsearch":"^9.0.0",'
            b'"@aws-sdk/client-s3":"^3.0.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/express/src/app.js",
            b'import express from "express";\n'
            b"const app = express();\n"
            b'app.get("/health", (req, res) => res.json({ ok: true }));\n',
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/utils/elastic.js",
            b'import { Client } from "@elastic/elasticsearch";\n'
            b"export const es = new Client();\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/utils/search2.js",
            b'import { Client } from "@elastic/elasticsearch";\n'
            b"export const es2 = new Client();\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express/src/utils/s3.js",
            b'import { S3Client } from "@aws-sdk/client-s3";\n'
            b"export const s3 = new S3Client({});\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    overview = _build_diagram_from_arch(arch, "system_overview")
    comp = _build_diagram_from_arch(arch, "component_architecture")
    flow = _build_diagram_from_arch(arch, "data_flow")

    assert overview.scope.architecture_version_id == arch.architecture_version_id
    assert comp.scope.architecture_version_id == arch.architecture_version_id
    assert flow.scope.architecture_version_id == arch.architecture_version_id
    assert len(flow.nodes) == 0 and len(flow.edges) == 0

    ov_nodes = {n.id: n for n in overview.nodes}
    ov_groups = {g.id: g for g in overview.groups}
    es_edges = [
        e
        for e in overview.edges
        if ov_nodes.get(e.target_visual_id, None)
        and ov_nodes[e.target_visual_id].name == "Elasticsearch"
    ]
    s3_edges = [
        e
        for e in overview.edges
        if ov_nodes.get(e.target_visual_id, None)
        and ov_nodes[e.target_visual_id].name == "Amazon S3"
    ]
    assert len(es_edges) == 1
    assert len(s3_edges) == 1
    assert es_edges[0].source_visual_id in ov_groups
    # Multiple modules (elastic.js, search2.js) aggregated, original members preserved
    assert len(es_edges[0].members) >= 2
    assert {m.source.logical_id for m in es_edges[0].members} >= {
        e.logical_id for e in arch.entities if e.name in {"elastic.js", "search2.js"}
    }
    # Component Architecture retains the module relationships inside one
    # boundary-projected presentation bundle.
    comp_nodes = {n.id: n for n in comp.nodes}
    comp_es_edges = [
        e
        for e in comp.edges
        if comp_nodes.get(e.target_visual_id)
        and comp_nodes[e.target_visual_id].name == "Elasticsearch"
    ]
    assert len(comp_es_edges) == 1
    assert comp_es_edges[0].bundle
    assert len(comp_es_edges[0].members) >= 2
    assert {m.source.logical_id for m in comp_es_edges[0].members} >= {
        e.logical_id for e in arch.entities if e.name in {"elastic.js", "search2.js"}
    }


def test_settings_env_to_compose_resolution_and_cross_app_pipeline() -> None:
    files = [
        (
            "compose.yml",
            b"services:\n"
            b"  postgres:\n"
            b"    image: postgres:16\n"
            b"    environment:\n"
            b"      POSTGRES_DB: appdb\n"
            b"  rabbitmq:\n"
            b"    image: rabbitmq:3.13\n"
            b"  neo4j:\n"
            b"    image: neo4j:5.26\n"
            b"  api:\n"
            b"    image: python:3.14\n"
            b"    build: ./backend/api\n"
            b"    depends_on:\n"
            b"      - postgres\n"
            b"      - rabbitmq\n"
            b"      - neo4j\n"
            b"    environment:\n"
            b"      DATABASE_URL: postgresql://u:env_pg_secret@postgres:5432/appdb\n"
            b"      CELERY_BROKER_URL: amqp://g:env_mq_secret@rabbitmq:5672//\n"
            b"      NEO4J_URI: bolt://neo4j:7687\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\ncelery==5.4.0\nneo4j==5.26.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/config.py",
            b"from pydantic import SecretStr\n"
            b"from pydantic_settings import BaseSettings\n"
            b"class Settings(BaseSettings):\n"
            b"    database_url: SecretStr\n"
            b"    celery_broker_url: str = 'amqp://g:dflt_mq_secret@localhost:5672//'\n"
            b"    neo4j_uri: str = 'bolt://localhost:7687'\n"
            b"def get_settings(): return Settings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            b"from fastapi import FastAPI\n"
            b"from sqlalchemy import create_engine\n"
            b"from neo4j import GraphDatabase\n"
            b"from celery import Celery\n"
            b"from backend.api.config import get_settings, Settings\n"
            b"app = FastAPI()\n"
            b"@app.get('/api/v1/analyses')\n"
            b"def list_analyses(): return []\n"
            b"def init_db(settings: Settings):\n"
            b"    return create_engine(settings.database_url.get_secret_value())\n"
            b"s = get_settings()\n"
            b"driver = GraphDatabase.driver(s.neo4j_uri)\n"
            b"celery_app = Celery('app', broker=s.celery_broker_url)\n"
            b"class ApiWorker: pass\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "express/package.json",
            b'{"dependencies":{"express":"^5.0.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "express/src/app.js",
            b'import express from "express";\n'
            b"const app = express();\n"
            b'app.get("/api/v1/projects", (req, res) => res.json([]));\n'
            b"const baseUrl = 'http://127.0.0.1:8000/api/v1';\n"
            b"export async function startAnalysis() {\n"
            b"  return fetch(`${baseUrl}/analyses`);\n"
            b"}\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "frontend/package.json",
            b'{"dependencies":{"react":"^19.0.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "frontend/src/App.jsx",
            b'import React from "react";\n'
            b"export default function App() {\n"
            b"  fetch('/api/v1/projects');\n"
            b"  return <main />;\n"
            b"}\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "docs/adr/0001.md",
            b"# ADR-0001\nDjango talks to Redis.\n",
            ArtifactCategory.DOCUMENTATION,
            SupportLevel.PARTIAL,
        ),
    ]
    inspected, ir_doc, arch = _run_pipeline(files)
    for secret in ("env_pg_secret", "env_mq_secret", "dflt_mq_secret"):
        assert secret not in str(inspected)
        assert secret not in str(ir_doc)
        assert secret not in str(arch)

    pg = next(
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("deployment_service") == "postgres"
    )
    assert pg.metadata.get("identity_basis") == "configuration_to_deployment_match"
    evidence_by_id = {item.logical_id: item for item in arch.evidence}
    assert {
        evidence_by_id[key].metadata.get("manifest_type") for key in pg.evidence_ids
    } >= {"compose_env_endpoint", "compose_depends_on"}
    neo = next(
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("deployment_service") == "neo4j"
    )
    assert neo.metadata.get("identity_basis") == "configuration_to_deployment_match"
    mq = next(
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.MESSAGE_BROKER
        and e.metadata.get("deployment_service") == "rabbitmq"
    )
    assert mq.metadata.get("identity_basis") == "configuration_to_deployment_match"

    # Cross-application edges: React -> Express and Express -> FastAPI
    by_id = {e.logical_id: e for e in arch.entities}
    cross_edges = [
        (by_id[r.source_logical_id].name, by_id[r.target_logical_id].name)
        for r in arch.relationships
        if "m4.relationship.cross_application_client_evidence.v1"
        in r.metadata.get("transformation_rule_ids", ())
    ]
    assert ("react application", "express application") in cross_edges
    assert ("express application", "fastapi application") in cross_edges
    # ADR-only claim must not fabricate a relationship
    assert not any(
        e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "redis"
        for e in arch.entities
    )


def test_js_elasticsearch_client_fallback_consolidates_with_compose() -> None:
    files = [
        (
            "backend/express_server/package.json",
            b'{"name":"dd-express","dependencies":{"express":"^4.19.0","@elastic/elasticsearch":"^8.13.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/express_server/src/app.js",
            (
                b"import express from 'express';\nconst app = express();\n"
                b"app.get('/health', (_req, res) => res.json({ok:true}));\n"
                b"export default app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express_server/src/utils/elastic.js",
            (
                b"import { Client } from '@elastic/elasticsearch';\n"
                b"const client = new Client({\n"
                b"  node: process.env.ELASTICSEARCH_URL || 'http://elasticsearch:9200',\n"
                b"});\nexport default client;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "docker/docker-compose.yml",
            (
                b"services:\n  elasticsearch:\n"
                b"    image: docker.elastic.co/elasticsearch/elasticsearch:8.13.4\n"
                b'    ports:\n      - "9200:9200"\n'
            ),
            ArtifactCategory.INFRASTRUCTURE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    es_entities = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get(
            "infrastructure_technology", e.metadata.get("database_engine")
        )
        == "elasticsearch"
    ]
    assert len(es_entities) == 1
    assert es_entities[0].metadata.get("deployment_service") == "elasticsearch"


def test_compose_env_of_unrelated_service_does_not_bind_application() -> None:
    files = [
        (
            "compose.yml",
            b"services:\n  db:\n    image: postgres:16\n"
            b"  unrelated:\n    build: ./other\n    depends_on:\n      - db\n"
            b"    environment:\n      DATABASE_URL: postgresql://u:secret@db/app\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/api/config.py",
            b"from pydantic_settings import BaseSettings\n"
            b"class Settings(BaseSettings):\n    database_url: str\n"
            b"def get_settings(): return Settings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            b"from fastapi import FastAPI\nfrom sqlalchemy import create_engine\n"
            b"from backend.api.config import Settings\napp = FastAPI()\n"
            b"def init_db(settings: Settings):\n"
            b"    return create_engine(settings.database_url)\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    inspected, ir, arch = _run_pipeline(files)
    assert "secret@" not in str((inspected, ir, arch))
    deployed = next(
        e for e in arch.entities if e.metadata.get("deployment_service") == "db"
    )
    assert (
        deployed.metadata.get("identity_basis") != "configuration_to_deployment_match"
    )
    by_id = {entity.logical_id: entity for entity in arch.entities}
    assert not any(
        by_id[edge.source_logical_id].name == "fastapi application"
        and edge.target_logical_id == deployed.logical_id
        for edge in arch.relationships
    )
    shared_context_files = [
        (
            path,
            (
                content.replace(b"build: ./other", b"build: ./backend")
                if path == "compose.yml"
                else content
            ),
            category,
            support,
        )
        for path, content, category, support in files
    ] + [
        (
            "backend/other/manage.py",
            b"import django\ndjango.setup()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/other/requirements.txt",
            b"django==5.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
    ]
    _, _, ambiguous = _run_pipeline(shared_context_files)
    ambiguous_db = next(
        e for e in ambiguous.entities if e.metadata.get("deployment_service") == "db"
    )
    assert (
        ambiguous_db.metadata.get("identity_basis")
        != "configuration_to_deployment_match"
    )


def test_prisma_depends_on_alone_does_not_identify_database_instance() -> None:
    files = [
        (
            "backend/express_server/package.json",
            b'{"name":"dd-express","dependencies":{"express":"^4.19.0","@prisma/client":"^5.10.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/express_server/src/app.js",
            (
                b"import express from 'express';\nconst app = express();\n"
                b"app.get('/health', (_req, res) => res.json({ok:true}));\n"
                b"export default app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express_server/src/db/prisma.js",
            (
                b"import { PrismaClient } from '@prisma/client';\n"
                b"const prisma = new PrismaClient();\nexport default prisma;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express_server/prisma/schema.prisma",
            (
                b'datasource db {\n  provider = "postgresql"\n'
                b'  url      = env("DATABASE_URL")\n}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "docker/docker-compose.yml",
            (
                b"services:\n  express:\n    build:\n"
                b"      context: ../backend/express_server\n    depends_on:\n"
                b"      - postgres\n  postgres:\n    image: postgres:16\n"
            ),
            ArtifactCategory.INFRASTRUCTURE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_entities = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get(
            "infrastructure_technology", e.metadata.get("database_engine")
        )
        == "postgresql"
    ]
    deployed = next(
        e for e in pg_entities if e.metadata.get("deployment_service") == "postgres"
    )
    configured = [
        e for e in pg_entities if e.metadata.get("deployment_service") is None
    ]
    assert configured
    by_id = {e.logical_id: e for e in arch.entities}
    assert not any(
        by_id[r.source_logical_id].name == "express application"
        and r.target_logical_id == deployed.logical_id
        for r in arch.relationships
    )
    bound_files = [
        (
            path,
            (
                content.replace(
                    b"  postgres:\n    image: postgres:16\n",
                    b"    environment:\n"
                    b"      DATABASE_URL: postgresql://user:prisma_secret@postgres/app\n"
                    b"  postgres:\n    image: postgres:16\n",
                )
                if path == "docker/docker-compose.yml"
                else content
            ),
            category,
            support,
        )
        for path, content, category, support in files
    ]
    inspected, ir, bound = _run_pipeline(bound_files)
    assert "prisma_secret" not in str((inspected, ir, bound))
    database = next(
        e for e in bound.entities if e.metadata.get("deployment_service") == "postgres"
    )
    assert (
        database.metadata.get("identity_basis") == "configuration_to_deployment_match"
    )
    evidence = {item.logical_id: item for item in bound.evidence}
    assert {
        evidence[key].metadata.get("manifest_type") for key in database.evidence_ids
    } >= {"prisma_datasource", "compose_env_endpoint", "compose_depends_on"}
    no_dep_files = [
        (
            path,
            (
                content.replace(b"    depends_on:\n      - postgres\n", b"")
                if path == "docker/docker-compose.yml"
                else content
            ),
            category,
            support,
        )
        for path, content, category, support in bound_files
    ]
    _, _, without_dep = _run_pipeline(no_dep_files)
    database = next(
        e
        for e in without_dep.entities
        if e.metadata.get("deployment_service") == "postgres"
    )
    assert (
        database.metadata.get("identity_basis") == "configuration_to_deployment_match"
    )
    evidence = {item.logical_id: item for item in without_dep.evidence}
    assert {
        evidence[key].metadata.get("manifest_type") for key in database.evidence_ids
    } >= {"prisma_datasource", "compose_env_endpoint", "compose_build_context"}
    cross_file = [
        (
            path,
            (
                content.replace(b"  postgres:\n    image: postgres:16\n", b"")
                if path == "docker/docker-compose.yml"
                else content
            ),
            category,
            support,
        )
        for path, content, category, support in no_dep_files
    ] + [
        (
            "other/compose.yml",
            b"services:\n  postgres:\n    image: postgres:16\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        )
    ]
    _, _, separate = _run_pipeline(cross_file)
    foreign = next(
        e
        for e in separate.entities
        if e.metadata.get("deployment_service") == "postgres"
    )
    assert foreign.metadata.get("identity_basis") != "configuration_to_deployment_match"
    evidence = {item.logical_id: item for item in separate.evidence}
    assert not any(
        evidence[key].metadata.get("manifest_type") == "compose_env_endpoint"
        for key in foreign.evidence_ids
    )
    other_port = [
        (
            path,
            content.replace(b"@postgres/app", b"@postgres:5555/app"),
            category,
            support,
        )
        for path, content, category, support in no_dep_files
    ]
    _, _, separate_port = _run_pipeline(other_port)
    declared = next(
        e
        for e in separate_port.entities
        if e.metadata.get("deployment_service") == "postgres"
    )
    assert (
        declared.metadata.get("identity_basis") != "configuration_to_deployment_match"
    )
    evidence = {item.logical_id: item for item in separate_port.evidence}
    assert not any(
        evidence[key].metadata.get("manifest_type") == "compose_env_endpoint"
        for key in declared.evidence_ids
    )


def test_sqlalchemy_settings_with_psycopg_driver_stays_conservatively_separate() -> (
    None
):
    files = [
        (
            "pyproject.toml",
            (
                b'[project]\nname = "app"\ndependencies = [\n'
                b'  "fastapi>=0.115.0", "sqlalchemy>=2.0",\n'
                b'  "psycopg>=3.1", "pydantic-settings>=2.0"\n]\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            (
                b"from fastapi import FastAPI\n"
                b"from backend.infra.postgres import Database\n"
                b"app = FastAPI()\n@app.get('/health')\n"
                b"def health():\n    return {'ok': True}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/platform/database.py",
            (
                b"from pydantic import SecretStr\n"
                b"from pydantic_settings import BaseSettings\n"
                b"class DatabaseSettings(BaseSettings):\n"
                b"    database_url: SecretStr\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/infra/postgres.py",
            (
                b"from sqlalchemy import create_engine\n"
                b"from backend.platform.database import DatabaseSettings\n"
                b"class Database:\n"
                b"    def __init__(self, settings: DatabaseSettings):\n"
                b"        self._engine = create_engine(\n"
                b"            settings.database_url.get_secret_value()\n"
                b"        )\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "infra/docker/compose.yml",
            (
                b"services:\n  postgres:\n    image: postgres:16\n"
                b'    ports:\n      - "5434:5432"\n'
            ),
            ArtifactCategory.INFRASTRUCTURE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_entities = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get(
            "infrastructure_technology", e.metadata.get("database_engine")
        )
        == "postgresql"
    ]
    # No Compose env var proves DATABASE_URL targets postgres:5432, so configured
    # and declared PostgreSQL remain conservatively distinct.
    assert len(pg_entities) == 2
    configured = next(
        e
        for e in pg_entities
        if e.metadata.get("evidence_basis") == "application_configured"
    )
    by_id = {e.logical_id: e for e in arch.entities}
    assert any(
        by_id[r.source_logical_id].name == "fastapi application"
        and r.target_logical_id == configured.logical_id
        for r in arch.relationships
    )


def test_react_express_mounted_prefix_does_not_misroute_to_fastapi() -> None:
    files = [
        (
            "frontend/package.json",
            b'{"name":"web","dependencies":{"react":"^18.3.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "frontend/src/App.jsx",
            (
                b"import React from 'react';\n"
                b"import { refresh } from './services/apiClient';\n"
                b"export function App() { return <div />; }\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "frontend/src/services/apiClient.js",
            (
                b"const API_BASE_URL = '/api/v1';\n"
                b"export async function refresh() {\n"
                b"  return fetch('/api/v1/auth/refresh');\n}\n"
                b"export function getArch(id) {\n"
                b"  return apiClient.get(`/analyses/${id}/architecture`);\n}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "express/package.json",
            b'{"name":"gw","dependencies":{"express":"^4.19.0"}}',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "express/src/app.js",
            (
                b"import express from 'express';\nconst app = express();\n"
                b"app.use('/api/v1', v1Router);\nexport default app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "express/src/routes/index.js",
            (
                b"import express from 'express';\n"
                b"const router = express.Router();\n"
                b"router.use('/auth', authRoutes);\n"
                b"router.use('/analyses', analysisRoutes);\n"
                b"router.post('/refresh', (_req, res) => res.json({ok:true}));\n"
                b"router.get('/:analysisId/architecture', "
                b"(_req, res) => res.json({}));\n"
                b"export default router;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "express/src/services/analysisGatewayService.js",
            (
                b"export async function fetchArch(baseUrl, analysisId) {\n"
                b"  const url = `${baseUrl}/analyses/${analysisId}/architecture`;\n"
                b"  return fetch(url);\n}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "pyproject.toml",
            b'[project]\nname = "api"\ndependencies = ["fastapi>=0.115.0"]\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            (
                b"from fastapi import FastAPI\napp = FastAPI()\n"
                b"@app.get('/analyses/{analysis_id}/architecture')\n"
                b"def get_arch(analysis_id: str):\n    return {}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    by_id = {e.logical_id: e for e in arch.entities}
    cross_edges = [
        (by_id[r.source_logical_id].name, by_id[r.target_logical_id].name)
        for r in arch.relationships
        if "m4.relationship.cross_application_client_evidence.v1"
        in r.metadata.get("transformation_rule_ids", ())
    ]
    assert ("react application", "express application") in cross_edges
    assert ("express application", "fastapi application") in cross_edges
    assert ("react application", "fastapi application") not in cross_edges


def test_celery_producer_queue_consumer_and_broker_dependency_distinct() -> None:
    files = [
        (
            "pyproject.toml",
            (
                b'[project]\nname = "app"\n'
                b'dependencies = ["fastapi>=0.115.0", "celery>=5.4"]\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            (
                b"from fastapi import FastAPI\n"
                b"from backend.platform.queue import AnalysisQueuePublisher\n"
                b"app = FastAPI()\n@app.get('/health')\n"
                b"def health():\n    return {'ok': True}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/platform/config.py",
            (
                b"from pydantic import Field\n"
                b"from pydantic_settings import BaseSettings\n"
                b"class Settings(BaseSettings):\n"
                b"    celery_broker_url: str = Field(\n"
                b'        default="amqp://guest:guest@localhost:5672//"\n'
                b"    )\n"
                b'    analysis_queue_name: str = Field(default="analysis.jobs")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/worker/celery_app.py",
            (
                b"from celery import Celery\n"
                b"celery_app = Celery(\n"
                b'    "app",\n'
                b'    broker="amqp://guest:guest@localhost:5672//",\n'
                b'    include=["backend.worker.tasks"],\n'
                b")\n"
                b"celery_app.conf.update(\n"
                b'    task_routes={"app.execute_analysis": '
                b'{"queue": "analysis.jobs"}}\n'
                b")\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/worker/tasks.py",
            (
                b"from celery import Task\n"
                b"from backend.worker.celery_app import celery_app\n"
                b'@celery_app.task(name="app.execute_analysis")\n'
                b"def execute_analysis(self: Task, analysis_id: str) -> None:\n"
                b"    return None\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/platform/queue.py",
            (
                b"from backend.worker.celery_app import celery_app\n"
                b"class AnalysisQueuePublisher:\n"
                b"    def publish(self, analysis_id: str) -> None:\n"
                b'        celery_app.send_task("app.execute_analysis", '
                b'kwargs={"analysis_id": analysis_id})\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    by_id = {e.logical_id: e for e in arch.entities}
    queues = [e for e in arch.entities if e.kind is ArchitectureEntityKind.QUEUE]
    assert len(queues) == 1
    produces = [
        r for r in arch.relationships if r.kind is ArchitectureRelationshipKind.PRODUCES
    ]
    consumes = [
        r for r in arch.relationships if r.kind is ArchitectureRelationshipKind.CONSUMES
    ]
    q_deps = [
        r
        for r in arch.relationships
        if r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.source_logical_id == queues[0].logical_id
        and by_id[r.target_logical_id].kind is ArchitectureEntityKind.MESSAGE_BROKER
    ]
    assert len(produces) == 1
    assert produces[0].target_logical_id == queues[0].logical_id
    assert len(consumes) == 1
    assert consumes[0].target_logical_id == queues[0].logical_id
    assert len(q_deps) == 1


def test_celery_missing_producer_does_not_fabricate_message_flow() -> None:
    files = [
        (
            "pyproject.toml",
            b'[project]\nname = "app"\ndependencies = ["celery>=5.4"]\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/worker/celery_app.py",
            (
                b"from celery import Celery\n"
                b"celery_app = Celery(\n"
                b'    "app",\n'
                b'    broker="amqp://guest:guest@localhost:5672//",\n'
                b'    include=["backend.worker.tasks"],\n'
                b")\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/worker/tasks.py",
            (
                b"from celery import Task\n"
                b"from backend.worker.celery_app import celery_app\n"
                b'@celery_app.task(name="app.execute_analysis")\n'
                b"def execute_analysis(self: Task, analysis_id: str) -> None:\n"
                b"    return None\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert not any(e.kind is ArchitectureEntityKind.QUEUE for e in arch.entities)
    assert not any(
        r.kind
        in {
            ArchitectureRelationshipKind.PRODUCES,
            ArchitectureRelationshipKind.CONSUMES,
        }
        for r in arch.relationships
    )
    assert any(e.kind is ArchitectureEntityKind.MESSAGE_BROKER for e in arch.entities)


def test_django_generated_starter_sqlite_suppressed_when_unused() -> None:
    files = [
        (
            "backend/django_server/requirements.txt",
            b"Django>=5.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/manage.py",
            (
                b"import os\n"
                b'os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nlp.settings")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/nlp/settings.py",
            (
                b"from pathlib import Path\n"
                b"BASE_DIR = Path(__file__).resolve().parent.parent\n"
                b'DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", '
                b'"NAME": BASE_DIR / "db.sqlite3"}}\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/redaction/models.py",
            b"from django.db import models\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert not any(
        e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "sqlite"
        for e in arch.entities
    )


def test_django_active_sqlite_and_unused_settings_module() -> None:
    files = [
        (
            "backend/django_server/requirements.txt",
            b"Django>=5.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/manage.py",
            (
                b"import os\n"
                b'os.environ.setdefault("DJANGO_SETTINGS_MODULE", '
                b'"nlp.settings_prod")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/nlp/settings_unused.py",
            (
                b'DATABASES = {"default": {"ENGINE": "django.db.backends.mysql", '
                b'"NAME": "unused"}}\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/nlp/settings_prod.py",
            (
                b"from pathlib import Path\n"
                b"BASE_DIR = Path(__file__).resolve().parent.parent\n"
                b'DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", '
                b'"NAME": BASE_DIR / "db.sqlite3"}}\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_server/redaction/models.py",
            (
                b"from django.db import models\n"
                b"class Item(models.Model):\n"
                b"    name = models.CharField(max_length=50)\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    dbs = [e for e in arch.entities if e.kind is ArchitectureEntityKind.DATABASE]
    assert len(dbs) == 1
    assert dbs[0].metadata.get("infrastructure_technology") == "sqlite"


def test_express_to_django_composed_url_prefix() -> None:
    files = [
        (
            "backend/express_app/package.json",
            b'{"name": "express-app", "dependencies": {"express": "^4.18.0"}}\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/express_app/src/app.js",
            (
                b"const express = require('express');\n"
                b"const app = express();\n"
                b"module.exports = app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/express_app/src/controllers/redact.controller.js",
            (
                b"const SERVICE_URL = process.env.SERVICE_URL || 'http://nlp:8000';\n"
                b"async function redact(req, res) {\n"
                b"  const r = await fetch(`${SERVICE_URL}/api/redact/`, {\n"
                b"    method: 'POST',\n"
                b"  });\n"
                b"  return res.json(await r.json());\n"
                b"}\n"
                b"module.exports = { redact };\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/requirements.txt",
            b"Django>=5.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/manage.py",
            (
                b"import os\n"
                b'os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nlp.settings")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/nlp/settings.py",
            b"INSTALLED_APPS = ['redaction']\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/nlp/urls.py",
            (
                b"from django.urls import path, include\n"
                b'urlpatterns = [path("api/", include("redaction.urls"))]\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/redaction/urls.py",
            (
                b"from django.urls import path\n"
                b"from .views import redact_view\n"
                b'urlpatterns = [path("redact/", redact_view, name="redact")]\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/django_app/redaction/views.py",
            b"def redact_view(request):\n    return None\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    apps_by_id = {
        e.logical_id: e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.APPLICATION
    }
    express_apps = [e for e in apps_by_id.values() if "express" in e.name.lower()]
    django_apps = [e for e in apps_by_id.values() if "django" in e.name.lower()]
    assert len(express_apps) == 1
    assert len(django_apps) == 1
    assert any(
        r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.source_logical_id == express_apps[0].logical_id
        and r.target_logical_id == django_apps[0].logical_id
        for r in arch.relationships
    )


def test_incomplete_celery_mapping_does_not_fabricate_consumer() -> None:
    files = [
        (
            "backend/requirements.txt",
            b"fastapi>=0.110\ncelery>=5.3\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "backend/app/main.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/app/producer.py",
            (
                b"from celery import Celery\n"
                b'celery_app = Celery("jobs", broker="amqp://broker:5672//")\n'
                b"def enqueue(item_id):\n"
                b"    celery_app.send_task(\n"
                b'        "jobs.orphan", args=[item_id], queue="orphan_q"\n'
                b"    )\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert not any(
        r.kind is ArchitectureRelationshipKind.CONSUMES for r in arch.relationships
    )


def test_ambiguous_cross_app_route_match_fails_closed() -> None:
    files = [
        (
            "caller/requirements.txt",
            b"flask>=3.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "caller/app.py",
            (
                b"from flask import Flask\n"
                b"import requests\n"
                b"app = Flask(__name__)\n"
                b"@app.route('/proxy')\n"
                b"def proxy():\n"
                b"    return requests.get('http://upstream/api/items').json()\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "svc_a/package.json",
            b'{"name": "svc-a", "dependencies": {"express": "^4.18.0"}}\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "svc_a/src/index.js",
            (
                b"const express = require('express');\n"
                b"const app = express();\n"
                b"app.get('/api/items', (req, res) => res.json([]));\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "svc_b/requirements.txt",
            b"fastapi>=0.110\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "svc_b/main.py",
            (
                b"from fastapi import FastAPI\n"
                b"app = FastAPI()\n"
                b"@app.get('/api/items')\n"
                b"def list_items():\n"
                b"    return []\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    apps = [e for e in arch.entities if e.kind is ArchitectureEntityKind.APPLICATION]
    caller_apps = [e for e in apps if "flask" in e.name.lower()]
    target_ids = {e.logical_id for e in apps if e not in caller_apps}
    assert len(caller_apps) == 1
    assert len(target_ids) == 2
    assert not any(
        r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and r.source_logical_id == caller_apps[0].logical_id
        and r.target_logical_id in target_ids
        for r in arch.relationships
    )


def test_compose_host_port_mapping_correlates_host_executed_app() -> None:
    files = [
        (
            "infra/compose.yml",
            (
                b"services:\n"
                b"  pg_store:\n"
                b"    image: postgres:16\n"
                b"    ports:\n"
                b'      - "5433:5432"\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "api_svc/requirements.txt",
            b"fastapi>=0.110\nsqlalchemy>=2.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "api_svc/app.py",
            (
                b"from fastapi import FastAPI\n"
                b"from sqlalchemy import create_engine\n"
                b"app = FastAPI()\n"
                b'engine = create_engine("postgresql+psycopg://u:p@localhost:5433/appdb")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_dbs = [
        e
        for e in arch.entities
        if e.kind is ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "postgresql"
    ]
    assert len(pg_dbs) == 1
    assert "pg_store" in pg_dbs[0].name


def test_persistence_write_operation_promotes_to_persists_to() -> None:
    files = [
        (
            "svc/package.json",
            (
                b'{"name": "ledger-svc", '
                b'"dependencies": {"express": "^4.18.0", "mongoose": "^8.0.0"}}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "svc/src/app.js",
            (
                b"const express = require('express');\n"
                b"const app = express();\n"
                b"module.exports = app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "svc/src/services/ledgerService.js",
            (
                b"const mongoose = require('mongoose');\n"
                b"mongoose.connect('mongodb://mongo:27017/ledger');\n"
                b"const Entry = mongoose.model('Entry', {});\n"
                b"async function recordEntry(doc) {\n"
                b"  return Entry.create(doc);\n"
                b"}\n"
                b"module.exports = { recordEntry };\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert any(
        r.kind is ArchitectureRelationshipKind.PERSISTS_TO
        and any(
            "explicit_persistence_write" in rule
            for rule in r.metadata.get("transformation_rule_ids", ())
        )
        for r in arch.relationships
    )


def test_controller_to_internal_processing_module_dependency() -> None:
    files = [
        (
            "svc/package.json",
            b'{"name": "doc-svc", "dependencies": {"express": "^4.18.0"}}\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "svc/src/app.js",
            (
                b"const express = require('express');\n"
                b"const app = express();\n"
                b"module.exports = app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "svc/src/utils/textExtractor.js",
            (
                b"function extractText(buf) { return buf.toString('utf8'); }\n"
                b"module.exports = { extractText };\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "svc/src/controllers/docController.js",
            (
                b"const { extractText } = require('../utils/textExtractor');\n"
                b"function handleDoc(req, res) {\n"
                b"  return res.send(extractText(req.body));\n"
                b"}\n"
                b"module.exports = { handleDoc };\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    by_id = {e.logical_id: e for e in arch.entities}
    assert any(
        r.kind is ArchitectureRelationshipKind.DEPENDS_ON
        and by_id[r.source_logical_id].kind is ArchitectureEntityKind.CONTROLLER
        and by_id[r.target_logical_id].kind is ArchitectureEntityKind.MODULE
        and "textExtractor.js" in by_id[r.target_logical_id].name
        for r in arch.relationships
    )


def test_http_route_users_profile_is_not_rejected_as_macos_host_path() -> None:
    files = [
        (
            "api/package.json",
            b'{"name": "api", "dependencies": {"express": "^4.18.0"}}\n',
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "api/src/app.js",
            (
                b"const express = require('express');\n"
                b"const app = express();\n"
                b"app.get('/users/profile', (req, res) => res.json({}));\n"
                b"module.exports = app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert any(
        e.kind is ArchitectureEntityKind.ENDPOINT
        and e.metadata.get("path") == "/users/profile"
        for e in arch.entities
    )


def test_generic_js_persistence_to_data_repository_and_data_flow() -> None:
    """Verify Prisma + ES writes emit PERSISTS_TO and populate DATA_FLOW."""
    from backend.platform.analysis.architecture.dto import (
        ArchitectureEntityResponse,
        ArchitectureEvidenceResponse,
        ArchitectureRelationshipResponse,
    )
    from backend.platform.diagrams.builders import DataFlowBuilder
    from backend.platform.diagrams.configuration import DiagramLimits
    from backend.platform.diagrams.contracts import (
        CanonicalDiagramScope,
        CompletenessSnapshot,
        DiagramTemplate,
    )
    from backend.platform.diagrams.query import DiagramInput, _project

    files = [
        (
            "infra/compose.yml",
            (
                b"services:\n"
                b"  ledger-api:\n"
                b"    build: ../ledger-api\n"
                b"    depends_on:\n"
                b"      - pg\n"
                b"      - es\n"
                b"  pg:\n"
                b"    image: postgres:16\n"
                b"  es:\n"
                b"    image: elasticsearch:8.11\n"
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/package.json",
            (
                b'{"name": "ledger-api", "dependencies": '
                b'{"express": "^4.18.0", "@prisma/client": "^5.0.0", '
                b'"@elastic/elasticsearch": "^8.11.0"}}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/prisma/schema.prisma",
            (
                b'datasource db {\n  provider = "postgresql"\n'
                b'  url = env("DATABASE_URL")\n}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/src/app.js",
            (
                b"import express from 'express';\n"
                b"const app = express();\nexport default app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/src/db/store.js",
            (
                b"import { PrismaClient } from '@prisma/client';\n"
                b"const prisma = new PrismaClient();\nexport default prisma;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/src/controllers/orders.controller.js",
            (
                b"import prisma from '../db/store.js';\n"
                b"export async function createOrder(req, res) {\n"
                b"  const item = await prisma.order.create({ data: req.body });\n"
                b"  return res.json(item);\n"
                b"}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "ledger-api/src/search/indexer.js",
            (
                b"import { Client } from '@elastic/elasticsearch';\n"
                b"const client = new Client({\n"
                b"  node: process.env.ES_URL || 'http://es:9200',\n});\n"
                b"export async function indexOrder(order) {\n"
                b"  return client.index({ index: 'orders', document: order });\n"
                b"}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    by_id = {e.logical_id: e for e in arch.entities}

    persists = [
        r
        for r in arch.relationships
        if r.kind is ArchitectureRelationshipKind.PERSISTS_TO
    ]
    pairs = {
        (by_id[r.source_logical_id].name, by_id[r.target_logical_id].name)
        for r in persists
    }
    assert ("Store Repository", "PostgreSQL (prisma.postgresql, configured)") in pairs
    assert ("Indexer Repository", "Elasticsearch (es, declared)") in pairs
    assert ("Store Repository", "Elasticsearch (es, declared)") not in pairs
    assert (
        "Indexer Repository",
        "PostgreSQL (prisma.postgresql, configured)",
    ) not in pairs
    assert ("Store Repository", "PostgreSQL (pg, declared)") not in pairs

    # Verify DataFlowBuilder accepts PERSISTS_TO without converting DEPENDS_ON
    ent_resps = tuple(
        _project(
            ArchitectureEntityResponse(
                id=uuid4(),
                logical_id=e.logical_id,
                namespace=e.namespace,
                kind=e.kind.value,
                name=e.name,
                status=e.status.value,
                evidence_ids=e.evidence_ids,
                source_ir_keys=e.source_ir_keys,
                metadata=dict(e.metadata),
            )
        )
        for e in arch.entities
    )
    rel_resps = tuple(
        _project(
            ArchitectureRelationshipResponse(
                id=uuid4(),
                logical_id=r.logical_id,
                kind=r.kind.value,
                source_logical_id=r.source_logical_id,
                target_logical_id=r.target_logical_id,
                status=r.status.value,
                evidence_ids=r.evidence_ids,
                source_ir_keys=r.source_ir_keys,
                metadata=dict(r.metadata),
            )
        )
        for r in arch.relationships
    )
    ev_resps = tuple(
        _project(
            ArchitectureEvidenceResponse(
                id=uuid4(),
                logical_id=ev.logical_id,
                source_record_type=ev.source_record_type,
                path=ev.path,
                artifact_id=ev.artifact_id,
                source_fact_key=ev.source_fact_key,
                source_range=ev.source_range,
                producer_id=ev.producer_id,
                producer_version=ev.producer_version,
                strength=ev.strength.value,
                polarity=ev.polarity.value,
                metadata=dict(ev.metadata),
            )
        )
        for ev in arch.evidence
    )
    built = DataFlowBuilder().build(
        DiagramInput(
            scope=CanonicalDiagramScope(
                project_id=arch.project_id,
                architecture_version_id=arch.architecture_version_id,
                snapshot_id=arch.snapshot_id,
                analysis_id=arch.analysis_id,
                repository_id=arch.repository_id,
                sequence_number=1,
                canonical_digest="0" * 64,
                architecture_schema_version="1.0.0",
                ir_schema_version="1.0.0",
            ),
            completeness=CompletenessSnapshot(
                total_inventory_artifacts=len(files),
                analyzed_artifacts=len(files),
                failed_artifacts=0,
                total_syntax_documents=len(files),
                total_syntax_facts=1,
                source_entities=len(arch.entities),
                source_relationships=len(arch.relationships),
                source_unresolved_references=0,
                source_conflicts=0,
                architecture_entities=len(arch.entities),
                architecture_relationships=len(arch.relationships),
                architecture_unresolved_relationships=0,
                architecture_conflicts=0,
                is_partial=False,
            ),
            entities=ent_resps,
            relationships=rel_resps,
            evidence=ev_resps,
            unresolved=(),
            conflicts=(),
            evidence_total=len(ev_resps),
        ),
        DiagramLimits(),
    )
    assert built.spec.template is DiagramTemplate.DATA_FLOW
    assert len(built.spec.edges) == 2
    assert {e.label for e in built.spec.edges} == {"writes data", "indexes results"}


def test_read_only_database_usage_does_not_emit_persists_to() -> None:
    """Verify read-only Prisma queries do not fabricate PERSISTS_TO edges."""
    files = [
        (
            "infra/compose.yml",
            (
                b"services:\n  reader-api:\n    build: ../reader-api\n"
                b"    depends_on:\n      - pg\n  pg:\n    image: postgres:16\n"
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "reader-api/package.json",
            (
                b'{"name": "reader-api", "dependencies": '
                b'{"express": "^4.18.0", "@prisma/client": "^5.0.0"}}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "reader-api/prisma/schema.prisma",
            (
                b'datasource db {\n  provider = "postgresql"\n'
                b'  url = env("DATABASE_URL")\n}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "reader-api/src/app.js",
            (
                b"import express from 'express';\n"
                b"const app = express();\nexport default app;\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "reader-api/src/db/reader.js",
            (
                b"import { PrismaClient } from '@prisma/client';\n"
                b"const prisma = new PrismaClient();\n"
                b"export async function listOrders() {\n"
                b"  return prisma.order.findMany();\n}\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert not any(
        r.kind is ArchitectureRelationshipKind.PERSISTS_TO for r in arch.relationships
    )


def test_python_sqlalchemy_di_repository_persists_to_postgres_and_data_flow() -> None:
    """Verify DI SQLAlchemy writers emit PERSISTS_TO to configured PostgreSQL."""
    from backend.platform.analysis.architecture.dto import (
        ArchitectureEntityResponse,
        ArchitectureEvidenceResponse,
        ArchitectureRelationshipResponse,
    )
    from backend.platform.diagrams.builders import DataFlowBuilder
    from backend.platform.diagrams.configuration import DiagramLimits
    from backend.platform.diagrams.contracts import (
        CanonicalDiagramScope,
        CompletenessSnapshot,
        DiagramTemplate,
    )
    from backend.platform.diagrams.query import DiagramInput, _project

    files = [
        (
            "api/pyproject.toml",
            (
                b'[project]\nname = "orders-api"\n'
                b'dependencies = ["fastapi", "sqlalchemy", "psycopg"]\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "api/main.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/settings.py",
            (
                b"from pydantic import SecretStr\n"
                b"from pydantic_settings import BaseSettings\n"
                b"class DbSettings(BaseSettings):\n"
                b"    database_url: SecretStr\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/db.py",
            (
                b"from sqlalchemy import create_engine\n"
                b"from api.settings import DbSettings\n"
                b"def make_engine(settings: DbSettings):\n"
                b"    return create_engine(settings.database_url.get_secret_value())\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/repos/order_repository.py",
            (
                b"from sqlalchemy import update\n"
                b"from sqlalchemy.orm import Session\n"
                b"class OrderRepository:\n"
                b"    def __init__(self, session: Session) -> None:\n"
                b"        self._session = session\n"
                b"    def record(self, row) -> None:\n"
                b"        self._session.add(row)\n"
                b"        stmt = update(row).values(done=True)\n"
                b"        self._session.execute(stmt)\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/repos/audit_reader.py",
            (
                b"from sqlalchemy import select\n"
                b"from sqlalchemy.orm import Session\n"
                b"class AuditReader:\n"
                b"    def __init__(self, session: Session) -> None:\n"
                b"        self._session = session\n"
                b"    def fetch(self):\n"
                b"        seen = set()\n"
                b"        seen.add(1)\n"
                b"        return self._session.execute(select(1)).all()\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    by_id = {e.logical_id: e for e in arch.entities}
    persists = [
        r
        for r in arch.relationships
        if r.kind is ArchitectureRelationshipKind.PERSISTS_TO
    ]
    pairs = {
        (by_id[r.source_logical_id].name, by_id[r.target_logical_id].name)
        for r in persists
    }
    assert ("Order Repository", "PostgreSQL (DbSettings.database_url, configured)") in (
        pairs
    )
    assert all(src != "Audit Reader" for src, _ in pairs)

    ent_resps = tuple(
        _project(
            ArchitectureEntityResponse(
                id=uuid4(),
                logical_id=e.logical_id,
                namespace=e.namespace,
                kind=e.kind.value,
                name=e.name,
                status=e.status.value,
                evidence_ids=e.evidence_ids,
                source_ir_keys=e.source_ir_keys,
                metadata=dict(e.metadata),
            )
        )
        for e in arch.entities
    )
    rel_resps = tuple(
        _project(
            ArchitectureRelationshipResponse(
                id=uuid4(),
                logical_id=r.logical_id,
                kind=r.kind.value,
                source_logical_id=r.source_logical_id,
                target_logical_id=r.target_logical_id,
                status=r.status.value,
                evidence_ids=r.evidence_ids,
                source_ir_keys=r.source_ir_keys,
                metadata=dict(r.metadata),
            )
        )
        for r in arch.relationships
    )
    ev_resps = tuple(
        _project(
            ArchitectureEvidenceResponse(
                id=uuid4(),
                logical_id=ev.logical_id,
                source_record_type=ev.source_record_type,
                path=ev.path,
                artifact_id=ev.artifact_id,
                source_fact_key=ev.source_fact_key,
                source_range=ev.source_range,
                producer_id=ev.producer_id,
                producer_version=ev.producer_version,
                strength=ev.strength.value,
                polarity=ev.polarity.value,
                metadata=dict(ev.metadata),
            )
        )
        for ev in arch.evidence
    )
    built = DataFlowBuilder().build(
        DiagramInput(
            scope=CanonicalDiagramScope(
                project_id=arch.project_id,
                architecture_version_id=arch.architecture_version_id,
                snapshot_id=arch.snapshot_id,
                analysis_id=arch.analysis_id,
                repository_id=arch.repository_id,
                sequence_number=1,
                canonical_digest="0" * 64,
                architecture_schema_version="1.0.0",
                ir_schema_version="1.0.0",
            ),
            completeness=CompletenessSnapshot(
                total_inventory_artifacts=len(files),
                analyzed_artifacts=len(files),
                failed_artifacts=0,
                total_syntax_documents=len(files),
                total_syntax_facts=1,
                source_entities=len(arch.entities),
                source_relationships=len(arch.relationships),
                source_unresolved_references=0,
                source_conflicts=0,
                architecture_entities=len(arch.entities),
                architecture_relationships=len(arch.relationships),
                architecture_unresolved_relationships=0,
                architecture_conflicts=0,
                is_partial=False,
            ),
            entities=ent_resps,
            relationships=rel_resps,
            evidence=ev_resps,
            unresolved=(),
            conflicts=(),
            evidence_total=len(ev_resps),
        ),
        DiagramLimits(),
    )
    assert built.spec.template is DiagramTemplate.DATA_FLOW
    assert len(built.spec.edges) == 1
    assert {n.name for n in built.spec.nodes} == {
        "Order Repository",
        "PostgreSQL (DbSettings.database_url, configured)",
    }


def test_python_sqlalchemy_writer_fails_closed_when_multiple_postgres_dbs_exist() -> (
    None
):
    """Verify DI SQLAlchemy writer does not guess when 2 Postgres DBs exist in scope."""
    files = [
        (
            "api/pyproject.toml",
            (
                b'[project]\nname = "multi-db"\n'
                b'dependencies = ["fastapi", "sqlalchemy", "psycopg"]\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "api/main.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/db_primary.py",
            (
                b"from sqlalchemy import create_engine\n"
                b'e1 = create_engine("postgresql://pg1:5432/orders")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/db_analytics.py",
            (
                b"from sqlalchemy import create_engine\n"
                b'e2 = create_engine("postgresql://pg2:5432/analytics")\n'
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "api/repos/generic_repo.py",
            (
                b"from sqlalchemy.orm import Session\n"
                b"class GenericRepo:\n"
                b"    def write(self, session: Session, row) -> None:\n"
                b"        session.add(row)\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    assert not any(
        r.kind is ArchitectureRelationshipKind.PERSISTS_TO for r in arch.relationships
    )


def test_five_store_coexistence_in_data_flow_postgres_mongo_neo4j_es_celery() -> None:
    """Verify Postgres, Mongo, Neo4j, Elasticsearch, and Celery coexist."""
    from backend.platform.analysis.architecture.dto import (
        ArchitectureEntityResponse,
        ArchitectureEvidenceResponse,
        ArchitectureRelationshipResponse,
    )
    from backend.platform.diagrams.builders import DataFlowBuilder
    from backend.platform.diagrams.configuration import DiagramLimits
    from backend.platform.diagrams.contracts import (
        CanonicalDiagramScope,
        CompletenessSnapshot,
        DiagramTemplate,
    )
    from backend.platform.diagrams.query import DiagramInput, _project

    files = [
        (
            "infra/compose.yml",
            (
                b"services:\n"
                b"  pg:\n    image: postgres:16\n"
                b"  neo4j:\n    image: neo4j:5\n"
                b"  elasticsearch:\n    image: elasticsearch:8.11\n"
                b"  rabbitmq:\n    image: rabbitmq:3-management\n"
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "gateway/package.json",
            (
                b'{"name": "gateway", "dependencies": '
                b'{"express": "^4.18.0", "mongoose": "^8.0.0"}}\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "gateway/src/app.js",
            b"const express = require('express');\nmodule.exports = express();\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "gateway/src/repos/audit_repo.js",
            (
                b"const mongoose = require('mongoose');\n"
                b"mongoose.connect('mongodb://mongo:27017/audit');\n"
                b"const Audit = mongoose.model('Audit', {});\n"
                b"module.exports = { save: (d) => Audit.create(d) };\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/pyproject.toml",
            (
                b'[project]\nname = "core-api"\n'
                b'dependencies = ["fastapi", "sqlalchemy", "psycopg", '
                b'"neo4j", "elasticsearch", "celery"]\n'
            ),
            ArtifactCategory.CONFIGURATION,
            SupportLevel.FULL,
        ),
        (
            "core/main.py",
            b"from fastapi import FastAPI\napp = FastAPI()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/settings.py",
            (
                b"from pydantic import SecretStr\n"
                b"from pydantic_settings import BaseSettings\n"
                b"class DbSettings(BaseSettings):\n"
                b"    database_url: SecretStr\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/db.py",
            (
                b"from sqlalchemy import create_engine\n"
                b"from core.settings import DbSettings\n"
                b"def make_engine(settings: DbSettings):\n"
                b"    return create_engine(settings.database_url.get_secret_value())\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/repos/order_repository.py",
            (
                b"from sqlalchemy.orm import Session\n"
                b"class OrderRepository:\n"
                b"    def save(self, session: Session, row) -> None:\n"
                b"        session.add(row)\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/graph/projection_store.py",
            (
                b"from neo4j import GraphDatabase, Transaction\n"
                b"driver = GraphDatabase.driver('bolt://neo4j:7687')\n"
                b"_UPSERT = 'MERGE (n:Entity {id: $id}) SET n.ok = true'\n"
                b"def write_graph(tx: Transaction) -> None:\n"
                b"    tx.run(_UPSERT, id='1')\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/search/indexer.py",
            (
                b"from elasticsearch import Elasticsearch\n"
                b"es = Elasticsearch('http://elasticsearch:9200')\n"
                b"def write_index(doc) -> None:\n"
                b"    es.index(index='items', document=doc)\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/worker.py",
            (
                b"from celery import Celery\n"
                b"celery_app = Celery('tasks', broker='amqp://rabbitmq:5672//')\n"
                b"@celery_app.task(name='jobs.process', queue='jobs_q')\n"
                b"def process():\n"
                b"    return True\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "core/services/dispatcher.py",
            (
                b"from core.worker import celery_app\n"
                b"def dispatch() -> None:\n"
                b"    celery_app.send_task('jobs.process', queue='jobs_q')\n"
            ),
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)

    ent_resps = tuple(
        _project(
            ArchitectureEntityResponse(
                id=uuid4(),
                logical_id=e.logical_id,
                namespace=e.namespace,
                kind=e.kind.value,
                name=e.name,
                status=e.status.value,
                evidence_ids=e.evidence_ids,
                source_ir_keys=e.source_ir_keys,
                metadata=dict(e.metadata),
            )
        )
        for e in arch.entities
    )
    rel_resps = tuple(
        _project(
            ArchitectureRelationshipResponse(
                id=uuid4(),
                logical_id=r.logical_id,
                kind=r.kind.value,
                source_logical_id=r.source_logical_id,
                target_logical_id=r.target_logical_id,
                status=r.status.value,
                evidence_ids=r.evidence_ids,
                source_ir_keys=r.source_ir_keys,
                metadata=dict(r.metadata),
            )
        )
        for r in arch.relationships
    )
    ev_resps = tuple(
        _project(
            ArchitectureEvidenceResponse(
                id=uuid4(),
                logical_id=ev.logical_id,
                source_record_type=ev.source_record_type,
                path=ev.path,
                artifact_id=ev.artifact_id,
                source_fact_key=ev.source_fact_key,
                source_range=ev.source_range,
                producer_id=ev.producer_id,
                producer_version=ev.producer_version,
                strength=ev.strength.value,
                polarity=ev.polarity.value,
                metadata=dict(ev.metadata),
            )
        )
        for ev in arch.evidence
    )
    built = DataFlowBuilder().build(
        DiagramInput(
            scope=CanonicalDiagramScope(
                project_id=arch.project_id,
                architecture_version_id=arch.architecture_version_id,
                snapshot_id=arch.snapshot_id,
                analysis_id=arch.analysis_id,
                repository_id=arch.repository_id,
                sequence_number=1,
                canonical_digest="0" * 64,
                architecture_schema_version="1.0.0",
                ir_schema_version="1.0.0",
            ),
            completeness=CompletenessSnapshot(
                total_inventory_artifacts=len(files),
                analyzed_artifacts=len(files),
                failed_artifacts=0,
                total_syntax_documents=len(files),
                total_syntax_facts=1,
                source_entities=len(arch.entities),
                source_relationships=len(arch.relationships),
                source_unresolved_references=0,
                source_conflicts=0,
                architecture_entities=len(arch.entities),
                architecture_relationships=len(arch.relationships),
                architecture_unresolved_relationships=0,
                architecture_conflicts=0,
                is_partial=False,
            ),
            entities=ent_resps,
            relationships=rel_resps,
            evidence=ev_resps,
            unresolved=(),
            conflicts=(),
            evidence_total=len(ev_resps),
        ),
        DiagramLimits(),
    )
    assert built.spec.template is DiagramTemplate.DATA_FLOW
    node_names = {n.name for n in built.spec.nodes}
    assert "PostgreSQL (DbSettings.database_url, configured)" in node_names
    assert "MongoDB" in node_names
    assert "Neo4j (neo4j, declared)" in node_names
    assert "Elasticsearch (elasticsearch, declared)" in node_names
    assert any("Queue" in n for n in node_names)


def test_shared_settings_factory_consolidates_to_single_postgres() -> None:
    from backend.platform.diagrams.builders import (
        ComponentArchitectureBuilder,
        SystemOverviewBuilder,
    )
    from backend.platform.diagrams.configuration import DiagramLimits
    from backend.platform.diagrams.contracts import (
        CanonicalDiagramScope,
        DiagramTemplate,
    )
    from backend.platform.diagrams.query import (
        ArchitectureEntityResponse,
        ArchitectureEvidenceResponse,
        ArchitectureRelationshipResponse,
        CompletenessSnapshot,
        DiagramInput,
        _project,
    )

    files = [
        (
            "backend/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\npsycopg==3.2.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/config.py",
            b"from pydantic import SecretStr\n"
            b"from pydantic_settings import BaseSettings\n"
            b"class AppDbSettings(BaseSettings):\n"
            b"    database_url: SecretStr\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/di.py",
            b"from backend.config import AppDbSettings\n"
            b"def get_db_settings() -> AppDbSettings:\n"
            b"    return AppDbSettings()\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/infra/postgres.py",
            b"from sqlalchemy import create_engine\n"
            b"from backend.config import AppDbSettings\n"
            b"class Database:\n"
            b"    def __init__(self, settings: AppDbSettings):\n"
            b"        url = settings.database_url.get_secret_value()\n"
            b"        self._engine = create_engine(url)\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/diagrams/deps.py",
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"from backend.di import get_db_settings\n"
            b"def get_engine():\n"
            b"    raw = get_db_settings().database_url.get_secret_value()\n"
            b"    return create_engine(\n"
            b"        make_url(raw).set(drivername='postgresql+psycopg')\n"
            b"    )\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/reports/deps.py",
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"from backend.di import get_db_settings\n"
            b"def get_report_engine():\n"
            b"    return create_engine(\n"
            b"        make_url(\n"
            b"            get_db_settings().database_url.get_secret_value()\n"
            b"        ).set(drivername='postgresql+psycopg')\n"
            b"    )\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/app.py",
            b"from fastapi import FastAPI\n"
            b"app = FastAPI()\n"
            b"@app.get('/health')\n"
            b"def health(): return {'ok': True}\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_entities = [
        e
        for e in arch.entities
        if e.kind == ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "postgresql"
    ]
    assert len(pg_entities) == 1
    pg = pg_entities[0]
    assert pg.name == "PostgreSQL (AppDbSettings.database_url, configured)"
    ev_by_id = {ev.logical_id: ev for ev in arch.evidence}
    ev_paths = {ev_by_id[eid].path for eid in pg.evidence_ids if eid in ev_by_id}
    assert {
        "backend/config.py",
        "backend/di.py",
        "backend/infra/postgres.py",
        "backend/diagrams/deps.py",
        "backend/reports/deps.py",
    } <= ev_paths

    ent_resps = tuple(
        _project(
            ArchitectureEntityResponse(
                id=uuid4(),
                logical_id=e.logical_id,
                namespace=e.namespace,
                kind=e.kind.value,
                name=e.name,
                status=e.status.value,
                evidence_ids=e.evidence_ids,
                source_ir_keys=e.source_ir_keys,
                metadata=dict(e.metadata),
            )
        )
        for e in arch.entities
    )
    rel_resps = tuple(
        _project(
            ArchitectureRelationshipResponse(
                id=uuid4(),
                logical_id=r.logical_id,
                kind=r.kind.value,
                source_logical_id=r.source_logical_id,
                target_logical_id=r.target_logical_id,
                status=r.status.value,
                evidence_ids=r.evidence_ids,
                source_ir_keys=r.source_ir_keys,
                metadata=dict(r.metadata),
            )
        )
        for r in arch.relationships
    )
    ev_resps = tuple(
        _project(
            ArchitectureEvidenceResponse(
                id=uuid4(),
                logical_id=ev.logical_id,
                source_record_type=ev.source_record_type,
                path=ev.path,
                artifact_id=ev.artifact_id,
                source_fact_key=ev.source_fact_key,
                source_range=ev.source_range,
                producer_id=ev.producer_id,
                producer_version=ev.producer_version,
                strength=ev.strength.value,
                polarity=ev.polarity.value,
                metadata=dict(ev.metadata),
            )
        )
        for ev in arch.evidence
    )
    d_input = DiagramInput(
        scope=CanonicalDiagramScope(
            project_id=arch.project_id,
            architecture_version_id=arch.architecture_version_id,
            snapshot_id=arch.snapshot_id,
            analysis_id=arch.analysis_id,
            repository_id=arch.repository_id,
            sequence_number=1,
            canonical_digest="0" * 64,
            architecture_schema_version="1.0.0",
            ir_schema_version="1.0.0",
        ),
        completeness=CompletenessSnapshot(
            total_inventory_artifacts=len(files),
            analyzed_artifacts=len(files),
            failed_artifacts=0,
            total_syntax_documents=len(files),
            total_syntax_facts=1,
            source_entities=len(arch.entities),
            source_relationships=len(arch.relationships),
            source_unresolved_references=0,
            source_conflicts=0,
            architecture_entities=len(arch.entities),
            architecture_relationships=len(arch.relationships),
            architecture_unresolved_relationships=0,
            architecture_conflicts=0,
            is_partial=False,
        ),
        entities=ent_resps,
        relationships=rel_resps,
        evidence=ev_resps,
        unresolved=(),
        conflicts=(),
        evidence_total=len(ev_resps),
    )
    for builder, tpl in (
        (SystemOverviewBuilder(), DiagramTemplate.OVERVIEW),
        (ComponentArchitectureBuilder(), DiagramTemplate.COMPONENT),
    ):
        built = builder.build(d_input, DiagramLimits())
        assert built.spec.template is tpl
        pg_nodes = [n for n in built.spec.nodes if "PostgreSQL" in n.name]
        assert len(pg_nodes) == 1
        assert pg_nodes[0].name == "PostgreSQL (AppDbSettings.database_url, configured)"


def test_distinct_settings_providers_and_ambiguous_engine_stay_separate() -> None:
    files = [
        (
            "backend/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\npsycopg==3.2.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/config.py",
            b"from pydantic import SecretStr\n"
            b"from pydantic_settings import BaseSettings\n"
            b"class PrimaryDbSettings(BaseSettings):\n"
            b"    database_url: SecretStr\n"
            b"class AnalyticsDbSettings(BaseSettings):\n"
            b"    database_url: SecretStr\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/app.py",
            b"from fastapi import FastAPI\n"
            b"from sqlalchemy import create_engine\n"
            b"from sqlalchemy.engine import make_url\n"
            b"from backend.config import PrimaryDbSettings, AnalyticsDbSettings\n"
            b"app = FastAPI()\n"
            b"@app.get('/health')\n"
            b"def health(): return {'ok': True}\n"
            b"def e1(s: PrimaryDbSettings):\n"
            b"    return create_engine(s.database_url.get_secret_value())\n"
            b"def e2(s: AnalyticsDbSettings):\n"
            b"    return create_engine(s.database_url.get_secret_value())\n"
            b"def e3(raw_url: str):\n"
            b"    return create_engine(\n"
            b"        make_url(raw_url).set(drivername='postgresql+psycopg')\n"
            b"    )\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_names = {
        e.name
        for e in arch.entities
        if e.kind == ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "postgresql"
    }
    assert len(pg_names) == 3
    assert "PostgreSQL (PrimaryDbSettings.database_url, configured)" in pg_names
    assert "PostgreSQL (AnalyticsDbSettings.database_url, configured)" in pg_names
    assert any(name.startswith("PostgreSQL (engine_") for name in pg_names)


def test_cross_app_shared_settings_consolidates_and_preserves_scopes() -> None:
    files = [
        (
            "backend/api/requirements.txt",
            b"fastapi==0.115.0\nsqlalchemy==2.0.0\npsycopg==3.2.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/admin/requirements.txt",
            b"flask==3.0.0\nsqlalchemy==2.0.0\npsycopg==3.2.0\n",
            ArtifactCategory.CONFIGURATION,
            SupportLevel.PARTIAL,
        ),
        (
            "backend/shared_db.py",
            b"from pydantic import SecretStr\n"
            b"from pydantic_settings import BaseSettings\n"
            b"class SharedDbSettings(BaseSettings):\n"
            b"    database_url: SecretStr\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/api/app.py",
            b"from fastapi import FastAPI\n"
            b"from sqlalchemy import create_engine\n"
            b"from backend.shared_db import SharedDbSettings\n"
            b"app = FastAPI()\n"
            b"@app.get('/items')\n"
            b"def items(): return []\n"
            b"def db(s: SharedDbSettings):\n"
            b"    return create_engine(s.database_url.get_secret_value())\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
        (
            "backend/admin/app.py",
            b"from flask import Flask\n"
            b"from sqlalchemy import create_engine\n"
            b"from backend.shared_db import SharedDbSettings\n"
            b"app = Flask(__name__)\n"
            b"@app.route('/admin')\n"
            b"def admin(): return 'ok'\n"
            b"def db(s: SharedDbSettings):\n"
            b"    return create_engine(s.database_url.get_secret_value())\n",
            ArtifactCategory.SOURCE_CODE,
            SupportLevel.FULL,
        ),
    ]
    _, _, arch = _run_pipeline(files)
    pg_entities = [
        e
        for e in arch.entities
        if e.kind == ArchitectureEntityKind.DATABASE
        and e.metadata.get("infrastructure_technology") == "postgresql"
    ]
    assert len(pg_entities) == 1
    pg = pg_entities[0]
    assert pg.metadata.get("shared_across_applications") is True
    assert set(pg.metadata.get("application_namespaces", ())) == {
        "root:fastapi",
        "root:flask",
    }
    deps_on_pg = [
        r
        for r in arch.relationships
        if r.kind == ArchitectureRelationshipKind.DEPENDS_ON
        and r.target_logical_id == pg.logical_id
    ]
    assert len(deps_on_pg) == 2
