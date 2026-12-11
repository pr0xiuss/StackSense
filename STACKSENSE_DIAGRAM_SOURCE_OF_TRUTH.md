# StackSense — Complete Technical Information Extraction for System Design Diagrams

> **Purpose:** Evidence-backed technical source of truth for generating the 19 System Design diagrams and application screenshot deliverables in `StackSense_System_Design_Case_Study.docx`.
> **Scope & Accuracy:** Grounded directly in repository source files, Alembic migrations, Mongoose schemas, Docker Compose / systemd configs, `master.txt`, `PROJECT_CONTEXT.md`, and integration tests. All secrets/credentials are redacted to environment variable names only.
> **Working Tree Note:** Audited on branch `feature_mannan` (`HEAD` `3729b44`) with uncommitted/untracked working-tree changes in `backend/platform/analysis/architecture/`, `backend/platform/diagrams/`, `backend/platform/graph/projection.py`, `express/src/controllers/intelligenceController.js`, `express/src/routes/intelligenceRoutes.js`, `frontend/src/components/intelligence/{OverviewCanvas,ArchitectureEntityBrowser,LocalDiagramInspector}.jsx`, `frontend/src/services/{overviewGraph,overviewLayoutProfiles,architectureBrowser}.js`, and `frontend/src/workers/overviewLayout.worker.js`.

---

## Status Classification Legend

- **IMPLEMENTED:** Verified directly in current source code.
- **CONFIGURED:** Established through `.env.example`, Docker Compose, `alembic.ini`, or `ops/systemd/` units.
- **TEST-VERIFIED:** Covered by an automated test in `express/tests/`, `tests/`, or `frontend/tests/`.
- **DOCUMENTED:** Present in `master.txt`, `PROJECT_CONTEXT.md`, ADRs, or `StackSense_System_Design_Case_Study.docx`, not independently verified in runtime/code.
- **INFERRED:** Supported by indirect source evidence without conclusive runtime proof.
- **UNRESOLVED:** Evidence is insufficient, gated behind disabled flags, or ambiguous.
- **NOT IMPLEMENTED:** Explicitly absent from the repository.

---

## 1. Executive Architecture Summary

StackSense is a **dual-authority Repository Intelligence and Architecture Analysis Platform** (`docs/architecture/adr/0001-express-python-integration.md:1-74`, **IMPLEMENTED**):

1. **Client Tier (React 18 SPA + Web Worker):** Served via Vite (`frontend/vite.config.js`), communicates **exclusively** with the Express Platform Gateway over `/api/v1/*` HTTP/JSON, `fetch`+`ReadableStream` SSE, and binary downloads (`frontend/src/services/apiClient.js:154-735`, **IMPLEMENTED**). Uses `@xyflow/react` and `elkjs` inside `overviewLayout.worker.js` for interactive diagrams (**IMPLEMENTED**).
2. **Platform Authority (Node.js / Express 4 + MongoDB):** Listens on `PORT` (default `5000`, `express/src/server.js:5`, **IMPLEMENTED**). Owns user identity, bcrypt passwords, JWT access tokens, HMAC-SHA256 rotated refresh tokens, 4-tier project RBAC (`owner`, `admin`, `developer`, `viewer`), project/repository registration, safe archive/GitHub/server-path ingestion, SHA-256 content-addressed storage (`express/data/storage` or `STORAGE_ROOT`), and authenticated HTTP/SSE/binary proxying to FastAPI (`express/src/services/analysisGatewayService.js`, **IMPLEMENTED**, **TEST-VERIFIED**).
3. **Analysis & Intelligence Authority (Python 3.14 / FastAPI + PostgreSQL 16):** Listens on port `8000` (`README.md:116`, `express/src/config/analysisConfig.js:13-14`, **CONFIGURED**). Owns analysis lifecycle, Celery/RabbitMQ job orchestration, deterministic multi-language inspection & bounded OS-isolated AST parsing (`tree-sitter`, Python `ast`, `PyYAML`), IR v1, identity resolution, canonical `ArchitectureVersion` models, Neo4j graph projection/querying, Elasticsearch search/knowledge retrieval, 4-template diagram generation, and ReportLab PDF reporting (**IMPLEMENTED**).
4. **Asynchronous Worker Fleet (Celery 5.6 + RabbitMQ 3.13):** Three queues (`analysis.jobs`, `graph.projections`, `graph.maintenance`) and Beat periodic schedules for job recovery, graph reconciliation, heartbeats, and conditional delivery reconciliation (`backend/worker/celery_app.py:20-98`, **IMPLEMENTED**, **CONFIGURED**).
5. **Derived Analytical Stores:**
   - **Neo4j 5.26.33 Community:** Version-isolated `:ProjectionManifest`, `:ArchitectureEntity`, and `[:ARCH_RELATIONSHIP]` projections (`backend/platform/graph/projection_store.py:33,109,128`, **IMPLEMENTED**).
   - **Elasticsearch 9.5.6 + Kibana 9.5.6:** TLS + `xpack.security` cluster storing generation-pinned search/knowledge indices (`infra/docker/search.compose.yml:14-75`, `backend/platform/knowledge/es_backend.py`, **IMPLEMENTED**, **CONFIGURED**).

---

## 2. Actual vs. Documented Architecture Discrepancies

| Area | Case Study / Docs Claim | Actual Codebase Reality | Status & Source |
|---|---|---|---|
| **Neo4j Graph Schema Labels** | `StackSense_System_Design_Case_Study.docx` Sec 6.3 states `(:ArchNode)` and `[:RELATES_TO]`. | Actual Cypher uses `:ArchitectureEntity` (`projection_key`), `:ProjectionManifest` (`generation_key`), and `[:ARCH_RELATIONSHIP]` (`projection_key`). | **IMPLEMENTED** (`backend/platform/graph/neo4j.py:60`, `projection_store.py:33,109,128`) |
| **Legacy Phase 2 Python Routers** | Case study treats Express/MongoDB as sole platform authority. | `backend/api/v1/router.py:27-31` still mounts `auth`, `projects`, `project_access`, `repositories`, `ingestions` backed by PostgreSQL tables; superseded for live UI by Express/MongoDB per `ADR-0001`. | **IMPLEMENTED** (`backend/api/v1/router.py:27-31`, `ADR-0001:69-70`) |
| **MongoDB in Docker Compose** | Case study Fig 7.1 includes MongoDB in containerized topology. | `compose.yml`, `infra/docker/compose.yml`, `search.compose.yml` define Postgres, RabbitMQ, Neo4j, Elasticsearch, Kibana — **no MongoDB container**. Express connects to `MONGODB_URI` (`mongodb://localhost:27017/stacksense`). | **NOT IMPLEMENTED** in Compose (`express/src/config/db.js:9`) |
| **Reverse Proxy (Nginx / TLS)** | Case study Sec 7 mentions reverse proxy & external TLS termination. | **No Nginx/Caddy/Traefik config** exists in repo; Vite dev server proxies `/api` -> `localhost:5000` (`frontend/vite.config.js:9-14`). | **NOT IMPLEMENTED** in repo |
| **P5 Feature Flags Default Off** | Case study describes Diagrams, Search, Reports, and Graph Projections as active capabilities. | `.env.example:25,81,108-118` defaults `GRAPH_PROJECTION_DISPATCH_ENABLED=false`, `DELIVERY_DISPATCH_ENABLED=false`, `DIAGRAM_ENABLED=false`, `STACKSENSE_LOCAL_DIAGRAMS=false`, `REPORT_ENABLED=false`. Local diagram endpoints are dev-only (`diagrams.py:316-389`). | **CONFIGURED** (`.env.example:25,81,108-118`) |
| **Prometheus / Grafana / OTel** | Monitoring/alerting designs often assume metrics exporters. | **No Prometheus, Grafana, or OpenTelemetry** exists. Monitoring uses Python `StreamHandler`, `analysis_events`, `/health` probes, Kibana (`5601`), RabbitMQ UI (`15672`), Neo4j (`7474`). | **NOT IMPLEMENTED** (`backend/platform/logging.py:13-34`) |
| **Stale `authApi.js` JSDoc** | `frontend/src/api/authApi.js:3` comment says *"Interacts directly with the backend FastAPI /api/v1/auth"*. | Actually calls relative `/api/v1/auth/...` (Express) and is unused by `App.jsx` (legacy test helper only). | **IMPLEMENTED** (`frontend/src/api/authApi.js:3,6`) |
| **Postman / Insomnia & PDFs** | Appendix I & II reserve space for API/PDF/UI screenshots. | **No Postman/Insomnia collections, UI screenshots, or generated PDFs** are committed in the repo (only 4 reference diagram PNGs at repo root). | **NOT IMPLEMENTED** (workspace audit) |

---

## 3. System Context & High-Level Component Inventory (Fig 4.1 & Fig 4.2)

### 3.1 Fig 4.1 — C4 Level 1 System Context Inventory

- **External Actors (RBAC Roles & Automated Systems):**
  - **Project Owner / Admin / Developer / Viewer:** Authenticated human users accessing StackSense via web browser (`express/src/constants/projectRoles.js:7-14`, **IMPLEMENTED**).
  - **Unauthenticated Visitor:** Can view Landing, Login, Signup, and public `/api/v1/health` (`frontend/src/App.jsx:206-228`, **IMPLEMENTED**).
  - **External GitHub (`codeload.github.com`):** Outbound HTTPS tar.gz fetch when `source_type === 'github'` (`express/src/services/acquisition/githubHandler.js:210-267`, **IMPLEMENTED**, **TEST-VERIFIED**).
- **System Boundary & Browser Rule:**
  - **Verified Rule:** The browser communicates **exclusively through Express** (`/api/v1/*`). Zero direct calls to FastAPI (`:8000`), PostgreSQL, MongoDB, RabbitMQ, Neo4j, or Elasticsearch exist in `frontend/src/` (**IMPLEMENTED**).
- **Level 1 Connections:**

| Source | Destination | Protocol / Port | Purpose & Auth Boundary | Status |
|---|---|---|---|---|
| Browser (React SPA) | Express Gateway | HTTP/HTTPS (`:5000`, Vite proxy `/api`) | Auth, RBAC, CRUD, archive upload, SSE stream, diagram/PDF download. Auth: `Authorization: Bearer <JWT>`. | **IMPLEMENTED**, **TEST-VERIFIED** |
| Express Gateway | MongoDB | MongoDB Wire (`:27017`) | Persist Users, RefreshTokens, Projects, ProjectAccess, Repositories, Ingestions, Revisions, Artifacts. | **IMPLEMENTED**, **TEST-VERIFIED** |
| Express Gateway | Content Storage (`STORAGE_ROOT`) | Local Filesystem I/O | Store/read SHA-256 deduplicated blobs (`content/<2-hex>/<sha256>`). | **IMPLEMENTED**, **TEST-VERIFIED** |
| Express Gateway | GitHub (`codeload.github.com`) | Outbound HTTPS (`:443`) | Fetch public/accessible repo tarballs on `github` ingestion. | **IMPLEMENTED**, **TEST-VERIFIED** |
| Express Gateway | FastAPI Analysis Engine | HTTP/SSE (`:8000/api/v1`) | Delegate analysis, architecture, graph, delivery, search, knowledge, diagram, report calls. Auth: `X-Service-Token` + `X-Actor-Id` + `X-Actor-Role` + `X-Project-Id`. | **IMPLEMENTED**, **TEST-VERIFIED** |
| FastAPI / Celery Workers | Express Internal API | HTTP (`:5000/api/v1/internal/*`) | Fetch revision manifest (no `storage_key`) & bounded artifact content (<= 50 MiB). Auth: `X-Service-Token` (`PLATFORM_API_SECRET_KEY`). | **IMPLEMENTED**, **TEST-VERIFIED** |
| FastAPI & Celery Workers | PostgreSQL 16 | TCP/SQL (`:5434` -> `:5432`) | Authoritative lifecycle, canonical architecture models, delivery, search/graph metadata. | **IMPLEMENTED**, **TEST-VERIFIED** |
| FastAPI & Celery Workers | RabbitMQ 3.13 | AMQP (`:5672`) | Task queuing (`analysis.jobs`, `graph.projections`, `graph.maintenance`). | **IMPLEMENTED**, **CONFIGURED** |
| Graph Workers & FastAPI | Neo4j 5.26.33 | Bolt (`:7687`) | Project `:ArchitectureEntity` / `[:ARCH_RELATIONSHIP]` and execute bounded graph queries. | **IMPLEMENTED**, **CONFIGURED** |
| Knowledge Workers & FastAPI | Elasticsearch 9.5.6 | HTTPS/TLS (`:9200`) | Index generation-pinned documents and run full-text/RAG evidence retrieval. | **IMPLEMENTED**, **CONFIGURED** |

### 3.2 Fig 4.2 — High-Level Container & Ownership Inventory

- **Express/MongoDB (`express/src/`):** Owns Auth (`authService.js`), Refresh Token rotation (`RefreshToken.js`), Projects & RBAC (`projectService.js`, `projectAccessService.js`, `projectAuthorization.js`), Repositories & Ingestion (`repositoryService.js`, `ingestionService.js`, `archiveExtractor.js`), CAS (`localStorageService.js`), and FastAPI/SSE/Binary proxy (`analysisGatewayService.js`).
- **FastAPI/PostgreSQL (`backend/`):** Owns Analysis Lifecycle (`analyses.py`), Bounded Inspection & AST (`inspection/`, `syntax/`), IR v1 (`ir/`), Identity & Canonical Builder (`architecture/`), Graph Projection & Query (`graph/`), Knowledge & Retrieval (`knowledge/`), Diagrams (`diagrams/`), Reports (`reports/`), and Delivery Coordination (`delivery/`).
- **RabbitMQ/Celery (`backend/worker/`):** `celery_app.py` routes 9 tasks across 3 queues (`analysis.jobs`, `graph.projections`, `graph.maintenance`) with `task_acks_late=True`, `task_reject_on_worker_lost=True`, and 3–5 Beat schedules.
- **React Flow / ELK (`frontend/src/`):** `OverviewCanvas.jsx` + `DiagramCanvas.jsx` + `overviewLayout.worker.js` (`elkjs`) + `ArchitectureEntityBrowser.jsx` + `ArchitectureExplorerPage.jsx` (Neo4j) + `RepositoryIntelligencePage.jsx`.

---

## 4. Use Case & RBAC Matrix (Fig 5.1)

Actors verified in `express/src/constants/projectRoles.js:7-14`, `express/src/services/projectAuthorization.js:26-123`, `backend/platform/analysis/application/dependencies.py:224-248`, and `backend/worker/celery_app.py`:

| Use Case / Operation | Owner | Admin | Developer | Viewer | Celery Worker | Beat Scheduler | Source Reference |
|---|---|---|---|---|---|---|---|
| Register / Login / Refresh / Logout | Public/Self | Public/Self | Public/Self | Public/Self | No | No | `authRoutes.js:19-54` |
| Create Project | Yes | Yes | Yes | Yes | No | No | `projectRoutes.js:25` |
| View Project / List Collaborators | Yes | Yes | Yes | Yes | No | No | `projectAuthorization.js:26-35` |
| Update Project Metadata | Yes | Yes | Yes | **No** | No | No | `projectAuthorization.js:60-69` |
| Delete Project / Manage Collaborators | Yes | Yes | **No** | **No** | No | No | `projectAuthorization.js:77-123` |
| Register / Update Repository | Yes | Yes | Yes | **No** | No | No | `repositoryService.js:30,112` |
| Delete Repository | Yes | Yes | **No** | **No** | No | No | `repositoryService.js:158` |
| Upload Archive / Trigger Ingestion | Yes | Yes | Yes | **No** | No | No | `ingestionService.js:126` |
| View Ingestions / Revisions / Artifacts | Yes | Yes | Yes | Yes | Internal | No | `ingestionService.js:366-479` |
| Trigger / Cancel Analysis | Yes | Yes | Yes | **No** | No | No | `analysisController.js:9,105`; `dependencies.py:238-248` |
| Monitor Analysis (REST / SSE / Diagnostics) | Yes | Yes | Yes | Yes | Writes | No | `analysisController.js:55-181` |
| Explore Architecture Model & Entities | Yes | Yes | Yes | Yes | Writes | No | `architectureController.js:11-155` |
| Query Neo4j Graph / Paths / Neighborhood | Yes | Yes | Yes | Yes | Projects | No | `graphController.js:18-227` |
| Trigger Graph Rebuild / Search Rebuild / Delivery Retry | Yes | Yes | **No** | **No** | Executes | Reconciles | `graphController.js:45`; `intelligenceController.js:46,128` |
| Search / Knowledge Query / Context / Evidence | Yes | Yes | Yes | Yes | Indexes | No | `intelligenceController.js:74-244` |
| View / Export Diagrams & Download PDF Reports | Yes | Yes | Yes | Yes | Renders | No | `intelligenceController.js:271-622` |
| Recover Undispatched/Stale Jobs & Reconcile Projections | No | No | No | No | Executes | Schedules | `celery_app.py:20-64` |

---

## 5. Data Flow Diagrams — Level 0 & Level 1 (Fig 5.2 & Fig 5.3)

### 5.1 Fig 5.2 — DFD Level 0 (Context)
- **External Entities:** Authenticated User (Owner/Admin/Developer/Viewer), External GitHub (`codeload.github.com`).
- **Single Core Process:** `0.0 StackSense Repository Intelligence Platform`.
- **Inputs:** Credentials, project/repo definitions, repository archives (`.zip`/`.tar.gz`) or GitHub URLs, analysis triggers, graph/search/diagram/report queries.
- **Outputs:** JWT/refresh tokens, project/repo metadata, live SSE stage/progress events, canonical architecture entities/relationships/evidence, interactive React Flow diagrams (JSON/SVG), Neo4j subgraphs/paths, Elasticsearch contextual results, ReportLab PDF reports.
- **Trust Boundaries:** Browser <-> Express (JWT/HTTPS), Express <-> FastAPI (`X-Service-Token` + delegated actor/project headers), Worker <-> Express Internal API (`X-Service-Token`, stripped `storage_key`), Parser Subprocess (`RLIMIT_*` + `seccomp` sandbox).

### 5.2 Fig 5.3 — DFD Level 1 (7 Processes & Data Stores)

| Process | Implementation Modules | Inputs | Outputs | Data Stores (R/W) |
|---|---|---|---|---|
| **1.0 Authentication & RBAC Validation** | `authController.js`, `authService.js`, `authenticate.js`, `projectAuthorization.js`, `dependencies.py:194-235` | Credentials, refresh tokens, Bearer JWT, `X-Service-Token` | Verified user context, rotated tokens, `DelegatedRequestContext` | **MongoDB** (`users`, `refresh_tokens`, `project_access`) R/W |
| **2.0 Project & Repository Governance** | `projectController.js`, `projectAccessController.js`, `repositoryController.js` | Project/repo payloads, collaborator role changes | Project, collaborator, and repository records | **MongoDB** (`projects`, `project_access`, `repositories`) R/W |
| **3.0 Archive Ingestion & Blob Storage** | `ingestionController.js`, `ingestionService.js`, `archiveExtractor.js`, `localStorageService.js` | Multipart archive, GitHub URL, or server path | Validated `RepositoryRevision`, `RepositoryArtifact` metadata, CAS blobs | **MongoDB** (`ingestions`, `repositoryrevisions`, `repositoryartifacts`) W; **CAS Storage** W |
| **4.0 Inspection & Bounded AST Extraction** | `backend/worker/tasks.py`, `inspection/{inventory,detection}.py`, `syntax/{executor,sandbox,python,javascript}.py` | `revision_id`, internal manifest + artifact streams (<=50 MiB) | F2 `RepositoryInspectionResult` (files, languages, frameworks, Compose/K8s, AST facts), diagnostics | **Express Internal API** R; **PostgreSQL** (`analyses`, `analysis_jobs`, `analysis_stages`, `analysis_events`, `analysis_diagnostics`) R/W |
| **5.0 IR v1 & Canonical Architecture Reconstruction** | `ir/service.py`, `architecture/{identity,builder,persistence,service}.py` | F2 `RepositoryInspectionResult` | Validated `IRDocument`, published `ArchitectureVersion` (entities, relationships, evidence, conflicts, unresolved) | **PostgreSQL** (`architecture_*` tables, `analyses.published_version_id`) W |
| **6.0 Graph & Search Projection** | `worker/graph_tasks.py`, `graph/projection*.py`, `knowledge/{projection,es_backend}.py`, `delivery/` | Published `ArchitectureVersion` | `:ArchitectureEntity` / `[:ARCH_RELATIONSHIP]` in Neo4j; generation-pinned ES indices | **PostgreSQL** (`graph_projection_*`, `search_*`, `delivery_*`) R/W; **Neo4j** W; **Elasticsearch** W |
| **7.0 Diagram Layout & Report Delivery** | `diagrams/{builders,local_layout,export}.py`, `reports/{preparation,pdf}.py`, `OverviewCanvas.jsx`, `overviewLayout.worker.js` | `ArchitectureVersion`, query/view filters | 4-template `DiagramSpec`/SVG/JSON, ELK layouts, deterministic ReportLab PDFs | **PostgreSQL** (`architecture_*`, `diagram_*`, `report_*`) R/W; **Neo4j** R; **Elasticsearch** R |

---

## 6. Detailed Component / Module Inventory (Fig 5.4)

### 6.1 Express Platform Gateway (`express/src/`)
- **Entry & Error Handling:** `app.js` (`createApp`), `server.js` (`startServer`, graceful `SIGTERM`/`SIGINT`), `middleware/errorHandler.js`.
- **Routes (`routes/`):** `index.js`, `authRoutes.js`, `userDirectoryRoutes.js`, `projectRoutes.js`, `projectAccessRoutes.js`, `repositoryRoutes.js`, `ingestionRoutes.js`, `analysisRoutes.js`, `architectureRoutes.js`, `graphRoutes.js`, `graphHealthRoutes.js`, `intelligenceRoutes.js`, `internalAnalysisSourceRoutes.js`.
- **Controllers & Services:** `auth/{authService,passwordService,tokenService}.js`, `projectService.js`, `projectAccessService.js`, `projectAuthorization.js`, `repositoryService.js`, `ingestionService.js`, `acquisition/{archiveExtractor,archiveHandler,githubHandler,serverPathHandler,sourceValidator,artifactClassifier}.js`, `storage/localStorageService.js`, `analysisGatewayService.js`, `internalAnalysisSourceService.js`.

### 6.2 Python FastAPI & Platform (`backend/`)
- **API & Errors:** `api/app.py`, `api/error_handlers.py`, `api/v1/router.py` + 16 v1 routers (`analyses.py`, `architecture.py`, `graph.py`, `delivery.py`, `diagrams.py`, `reports.py`, `knowledge.py`, `retrieval.py`, `health.py`, `system.py`, `root.py`, plus legacy `auth.py`, `projects.py`, `project_access.py`, `repositories.py`, `ingestions.py`).
- **Analysis Domain (`platform/analysis/`):** `inspection/` (`inventory.py`, `detection.py`), `syntax/` (`executor.py`, `sandbox.py`, `worker.py`, `python.py`, `javascript.py`), `ir/` (`model.py`, `service.py`), `architecture/` (`identity.py`, `builder.py`, `persistence.py`, `repository.py`, `service.py`, `validator.py`).
- **Graph (`platform/graph/`):** `neo4j.py`, `projection.py`, `projection_store.py`, `lifecycle.py`, `query_repository.py`, `query_service.py`, `health.py`, `query_health.py`.
- **Knowledge & Search (`platform/knowledge/`):** `es_backend.py`, `elasticsearch.py`, `projection.py`, `reader.py`, `retrieval.py`, `context.py`, `evidence.py`, `persistence.py`.
- **Diagrams & Reports (`platform/diagrams/`, `platform/reports/`):** `diagrams/{builders,layout,local_layout,export,persistence,service}.py` + `layout_runtime/local_elk_layout.mjs`; `reports/{preparation,pdf,persistence,service}.py`.
- **Delivery Coordination (`platform/delivery/`):** `persistence.py`, `reprojection.py`, `contracts.py`, `model.py`.

### 6.3 Celery Workers (`backend/worker/`)
- `celery_app.py`: queue routing + Beat schedule.
- `tasks.py`: `stacksense.execute_analysis`, `stacksense.recover_analysis_jobs`.
- `graph_tasks.py`: `stacksense.graph_runtime_heartbeat`, `stacksense.reconcile_graph_projections`, `stacksense.execute_graph_projection`, `stacksense.cleanup_graph_generation`.
- `delivery_tasks.py`: `stacksense.execute_delivery_work`, `stacksense.reconcile_delivery`, `stacksense.delivery_runtime_heartbeat`.

### 6.4 React Frontend (`frontend/src/`)
- **Pages (`pages/`):** `LandingPage.jsx`, `AuthPage.jsx`, `ProjectsDashboardPage.jsx`, `RepositoryDetailPage.jsx`, `AnalysisDetailPage.jsx`, `ArchitectureModelPage.jsx`, `ArchitectureExplorerPage.jsx`, `RepositoryIntelligencePage.jsx`.
- **Key Components:** `ProtectedRoute.jsx`, `ProjectMembersModal.jsx`, `AnalysisProgress.jsx`, `OverviewCanvas.jsx`, `DiagramCanvas.jsx`, `ArchitectureEntityBrowser.jsx`, `LocalDiagramInspector.jsx`.
- **Services & Workers:** `apiClient.js`, `overviewGraph.js`, `overviewLayoutProfiles.js`, `architectureBrowser.js`, `diagramAdapter.js`, `diagramService.js`, `architectureService.js`, `graphService.js`, `knowledgeService.js`, `reportService.js`, `workers/overviewLayout.worker.js` (`elkjs`, `networkSpacing.js`, `packDisconnected.js`).

---

## 7. Class / Domain Model Inventory (Fig 5.5)

- **Platform Governance (Mongoose Schemas in `express/src/models/`):**
  - `User` (`users`), `RefreshToken` (`refresh_tokens`), `Project` (`projects`), `ProjectAccess` (`project_access`, methods: `canRead`, `canCreate`, `canUpdate`, `canDelete`), `Repository` (`repositories`), `Ingestion` (`ingestions`, method: `canTransitionTo`), `RepositoryRevision` (`repositoryrevisions`), `RepositoryArtifact` (`repositoryartifacts`).
- **Analysis & Architecture (SQLAlchemy Models in `backend/platform/analysis/`):**
  - `AnalysisModel` (`analyses`), `AnalysisJobModel` (`analysis_jobs`), `AnalysisStageModel` (`analysis_stages`), `AnalysisEventModel` (`analysis_events`), `AnalysisDiagnosticModel` (`analysis_diagnostics`).
  - `ArchitectureVersionModel` (`architecture_versions`), `ArchitectureEntityModel` (`architecture_entities`), `ArchitectureRelationshipModel` (`architecture_relationships`), `ArchitectureUnresolvedRelationshipModel` (`architecture_unresolved_relationships`), `ArchitectureConflictModel` (`architecture_conflicts`), `ArchitectureEvidenceModel` (`architecture_evidence`) + 4 evidence join tables.
- **Pipeline Abstractions:**
  - `InventoryBuilder` (`inspection/inventory.py:122`), `DetectionService` (`inspection/detection.py:742`), `ParserExecutor` (`syntax/executor.py:253`), `PythonAstAdapter` (`syntax/python.py:1518`), `TreeSitterJsTsAdapter` (`syntax/javascript.py:80`), `IRConstructionService` (`ir/service.py:75`), `DiagramSpec` / `BuiltDiagram` (`diagrams/builders.py`), `PreparedReport` / `RenderedReport` (`reports/pdf.py`).

---

## 8. Analysis Activity Pipeline (Fig 5.6)

Verified stage sequence (`AnalysisStageName` in `backend/platform/analysis/domain/constants.py:214-226` & `worker/tasks.py:125-167`):
1. **Revision Selection & Request:** User selects `revision_id` -> `POST /api/v1/analyses`.
2. **Authorization & Delegation:** Express checks `requireCreateAccess` (`owner`/`admin`/`developer`) + `verifyChainForCreate` -> calls FastAPI with `X-Service-Token`.
3. **Transactional Persistence:** FastAPI persists `Analysis` (`created`/`queued`) + `AnalysisJob` (`pending`) + `AnalysisStage` rows in PostgreSQL **before** publishing to RabbitMQ (`ADR-0001:55`).
4. **Worker Acquisition & Recovery:** Celery worker (`analysis.jobs`) acquires job; if broker delivery fails, Beat `recover_analysis_jobs` republishes undispatched/stale jobs every `60s`.
5. **Bounded Artifact Retrieval:** Worker fetches manifest and streams artifact contents (<= 50 MiB, `PLATFORM_ARTIFACT_FETCH_CONCURRENCY=8`) from Express `/api/v1/internal/*`.
6. **Inspection & Detection:** `input_validation` -> `inventory` -> `language_detection` -> `framework_detection` (Compose & K8s YAML safe parsing; sensitive filenames excluded).
7. **Resource-Bounded Syntax Extraction (`syntax_extraction`):** `ParserExecutor` spawns up to 4 sandboxed child processes (`RLIMIT_AS=512MB`, `seccomp`, recycled every 64 files). Skipped/oversized files (>5 MiB) emit `AnalysisDiagnostic` warnings.
8. **IR Normalization (`ir_construction`):** Normalizes into F3 `IRDocument` with host-path & secret guards.
9. **Identity Resolution & Architecture Build (`identity_resolution`, `architecture_build`):** Resolves scoped identities (failing closed on ambiguity), builds canonical entities/relationships/evidence/conflicts.
10. **Immutable Publication Barrier:** Transitions `ArchitectureVersion` to `published` and sets `analyses.published_version_id`; analysis reaches terminal state (`completed` / `completed_with_warnings` / `failed` / `cancelled`).
11. **Downstream Projections:** Beat `reconcile_graph_projections` (5s in `.env.example`, 60s default) dispatches Neo4j projection (`graph.projections`); conditional `delivery` / `search` projections index into Elasticsearch and build diagram/report artifacts when enabled.

---

## 9. Repository Analysis & Live SSE Sequence (Fig 5.7)

1. **Browser -> Express:** `POST /api/v1/analyses` `{ project_id, repository_id, revision_id }` (`Bearer <JWT>`).
2. **Express -> MongoDB:** `authenticate` verifies JWT & user; `authorizeCreateAnalysis` checks `ProjectAccess` (`owner`/`admin`/`developer`); `verifyChainForCreate` confirms `Project -> Repository -> RepositoryRevision` in MongoDB.
3. **Express -> FastAPI:** `POST /api/v1/analyses` with `X-Service-Token`, `X-Actor-Id`, `X-Actor-Role`, `X-Project-Id`, `X-Correlation-Id`.
4. **FastAPI -> PostgreSQL:** Commits `analyses`, `analysis_jobs`, `analysis_stages`, initial `analysis_events`.
5. **FastAPI -> RabbitMQ:** Publishes `stacksense.execute_analysis` (job/analysis IDs only) to `analysis.jobs`; returns `202 Accepted` to Express -> Browser.
6. **Browser -> Express -> FastAPI (SSE):** Browser `useAnalysisLiveStatus` opens `fetch` stream to `GET /api/v1/analyses/:analysisId/events?project_id=...` (supports `Last-Event-ID` / `after_sequence` replay; falls back to 3s REST polling on disconnect).
7. **Celery Worker <-> Express Internal API:** Worker fetches `GET /api/v1/internal/.../manifest` and `.../artifacts/:id/content` (`X-Service-Token`).
8. **Celery Worker -> PostgreSQL:** Executes stages, appends `analysis_events` (`sequence_number >= 1`), and publishes `ArchitectureVersion` (`published`).
9. **Beat -> RabbitMQ -> Graph/Search Workers -> Neo4j/Elasticsearch:** Reconciler dispatches `stacksense.execute_graph_projection` -> Neo4j `:ArchitectureEntity`/`[:ARCH_RELATIONSHIP]` write + PostgreSQL `graph_projection_resources` activation; Search/Delivery workers index into Elasticsearch when enabled.

---

## 10. Authentication, Token Rotation & Archive Ingestion Sequence (Fig 5.8)

### 10.1 Auth & Token Rotation (`express/src/services/auth/`)
1. **Register (`POST /api/v1/auth/register`):** `passwordService.validate` (8–128 chars, `<= 72` UTF-8 bytes) -> `bcrypt.hash` (`rounds=12` prod / `4` test) -> `User.save()` (unique `email`, `username` -> `409` on duplicate) -> `201 Created`.
2. **Login (`POST /api/v1/auth/login`):** Lookup `User` by `email` or `username` with `+password_hash` -> `dummyVerify` if missing -> `bcrypt.compare` -> check `is_active` (`403 user_inactive`) -> `tokenService.createAccessToken` (`HS256`, `3600s`) + `createRefreshToken` (`32` random bytes, HMAC-SHA256 hashed via `REFRESH_TOKEN_HMAC_KEY`, `30d`) -> save `RefreshToken` -> `200 OK`.
3. **Refresh Rotation (`POST /api/v1/auth/refresh`):** Atomic `RefreshToken.findOneAndUpdate({ token_hash, revoked_at: null, expires_at: { $gt: now } }, { $set: { revoked_at: now } })` -> verify `User.is_active` (rollback `$unset` on failure) -> create new `RefreshToken` -> update old token `replaced_by_token_id` -> `200 OK`. Reusing a revoked token fails with `401`.
4. **Logout (`POST /api/v1/auth/logout`):** Hash `refresh_token` -> set `revoked_at: now` where `revoked_at: null` -> `204 No Content`.

### 10.2 Archive Ingestion (`express/src/controllers/ingestionController.js`, `ingestionService.js`)
1. **Upload (`POST .../ingestions/upload`):** Multer writes temp file to `os.tmpdir()/stacksense_uploads` (`.zip`, `.tar`, `.tar.gz`, `.tgz`, max `500 MB`).
2. **Ingestion Lock:** Create `Ingestion` (`pending` -> `processing`); partial unique index `{ repository_id: 1 }` (`status: 'processing'`) prevents concurrent ingestions on one repository.
3. **Extraction & Defenses (`archiveExtractor.js`):** Compute streaming SHA-256 `sourceHash`; block null bytes, `..`, leading `/`/`\`, drive letters, Windows reserved names, symlinks (`0o120000` / `SymbolicLink`), nested archives `> 2`, file count `> 50,000`, extracted size `> 1 GB`, compression ratio `> 100:1`.
4. **Validation & Classification:** `SourceValidator` verifies `realpath` containment; `ArtifactClassifier` assigns 16 categories & 5 support levels (`> 5 MB` downgraded to `unsupported`).
5. **CAS Write & Rollback:** Stream each file to `storageRoot/content/<2-hex>/<sha256>` (deduplicated via `exists()`) -> persist `RepositoryRevision` & batch-insert `RepositoryArtifact`s -> mark `Ingestion` `completed`. On error, compensating `deleteMany` artifacts + `findByIdAndDelete` revision + mark `Ingestion` `failed`; `finally` deletes temp upload.

---

## 11. MongoDB Schema & ER Specification (Fig 6.1)

All collections use UUID v4 `String` `_id`s and disable `__v`. **MongoDB does not enforce relational foreign keys**; relationships are maintained via `ref` metadata and application-level service queries/hooks.

| Collection | Key Fields & Types | Constraints / Indexes | Relationships |
|---|---|---|---|
| `users` (`User.js`) | `_id` (UUID), `email` (String), `username` (String), `password_hash` (`select: false`), `is_active` (Bool, default `true`), `created_at`, `updated_at` | Unique `{ email: 1 }`, Unique `{ username: 1 }`; `username` regex `^[a-zA-Z0-9_]{3,30}$` | 1:N `RefreshToken`, 1:N `ProjectAccess` |
| `refresh_tokens` (`RefreshToken.js`) | `_id` (UUID), `user_id` (UUID, ref `User`), `token_hash` (String), `expires_at` (Date), `revoked_at` (Date/null), `replaced_by_token_id` (UUID/null), `created_at`, `updated_at` | Unique `{ token_hash: 1 }`, Index `{ user_id: 1 }` | N:1 `User`, 0..1 self-link `replaced_by_token_id` |
| `projects` (`Project.js`) | `_id` (UUID), `name` (String <=255), `description` (String <=2000, null), `created_at`, `updated_at` | Index `{ created_at: -1 }`; `post('findOneAndDelete')` cascades `ProjectAccess` | 1:N `ProjectAccess`, 1:N `Repository` |
| `project_access` (`ProjectAccess.js`) | `_id` (UUID), `project_id` (UUID, ref `Project`), `user_id` (UUID), `role` (Enum: `owner\|admin\|developer\|viewer`), `created_at`, `updated_at` | Unique `{ project_id: 1, user_id: 1 }`, `{ user_id: 1 }`, `{ project_id: 1 }` | M:N junction `Project` <-> `User` |
| `repositories` (`Repository.js`) | `_id` (UUID), `project_id` (UUID, ref `Project`), `name` (String <=255), `description` (String <=2000), `status` (`'registered'`), `created_at`, `updated_at` | Unique `{ project_id: 1, name: 1 }`, `{ project_id: 1, created_at: 1 }`; delete cascades `Ingestion`, `Revision`, `Artifact` | N:1 `Project`, 1:N `Ingestion`, 1:N `RepositoryRevision` |
| `ingestions` (`Ingestion.js`) | `_id`, `project_id`, `repository_id`, `source_type` (`github\|archive\|server_path`), `source_reference`, `status` (`pending\|processing\|completed\|failed`), `error_code`, `error_message`, `started_at`, `completed_at` | Partial Unique `{ repository_id: 1 }` where `status='processing'`; `{ repository_id: 1, created_at: -1 }` | N:1 `Repository`, 1:0..1 `RepositoryRevision` |
| `repositoryrevisions` (`RepositoryRevision.js`) | `_id`, `project_id`, `repository_id`, `ingestion_id` (null), `revision_identifier`, `source_hash` (64), `total_files`, `total_bytes`, `created_at` (immutable) | Unique `{ repository_id: 1, revision_identifier: 1 }`, `{ project_id: 1, created_at: -1 }`; delete cascades `Artifact` | N:1 `Repository`, 1:N `RepositoryArtifact` |
| `repositoryartifacts` (`RepositoryArtifact.js`) | `_id`, `project_id`, `repository_id`, `revision_id`, `path` (<=4096), `size_bytes`, `content_hash` (64), `category` (16-enum), `support_level` (5-enum), `storage_key`, `created_at` (immutable) | Unique `{ revision_id: 1, path: 1 }`, indexed on `project_id`, `repository_id`, `revision_id` | N:1 `RepositoryRevision` |

---

## 12. PostgreSQL Schema & ER Specification (Fig 6.2)

Schema authority: 20 Alembic migrations in `backend/infra/migrations/versions/`. Note: `project_id`, `repository_id`, and `snapshot_id` (`revision_id`) are **opaque indexed UUIDs with no cross-DB FKs** (`ADR-0001:21-22`). Legacy Phase 2 tables (`users`, `user_credentials`, `refresh_tokens`, `projects`, `project_access`, `repositories`, `ingestions`, `repository_revisions`, `repository_artifacts`) also exist in migrations `efcb63702631`–`9296ffc9a48c` for historical reference.

### Active M1+ / P3–P5 Core Tables

| Table | PK & Foreign Keys | Key Constraints & Check Rules |
|---|---|---|
| `analyses` | PK `id`; FK `published_version_id` -> `architecture_versions.id` (`RESTRICT`) | `ck_analyses_status` (10 states); Partial Unique `(project_id, idempotency_key)` |
| `analysis_jobs` | PK `id`; FK `analysis_id` -> `analyses.id` (`CASCADE`) | `ck_analysis_jobs_status` (7 states), `attempt >= 1`, index `(status, heartbeat_at)` |
| `analysis_stages` | PK `id`; FK `analysis_id` (`CASCADE`), `job_id` (`SET NULL`) | Unique `(analysis_id, stage_name)`, `ck_analysis_stages_status` |
| `analysis_events` | PK `id`; FK `analysis_id` (`CASCADE`) | Unique `(analysis_id, sequence_number)`, `sequence_number >= 1` |
| `analysis_diagnostics` | PK `id`; FK `analysis_id` (`CASCADE`), `job_id` (`SET NULL`) | Indexed by `(analysis_id, severity)` and `(analysis_id, stage)` |
| `architecture_versions` | PK `id`; FK `analysis_id` (`CASCADE`), `diagnostic_id` (`SET NULL`) | Unique `(analysis_id)`, Unique `(repository_id, sequence_number)`, `state` in 4 values |
| `architecture_entities` | PK `id`; FK `version_id` -> `architecture_versions.id` (`CASCADE`) | Unique `(version_id, logical_id)`, Index `(version_id, kind)` |
| `architecture_relationships` | PK `id`; FK `version_id`, `source_entity_id`, `target_entity_id` (`CASCADE`) | Unique `(version_id, logical_id)`, Indexes on `(version_id, kind\|source\|target)` |
| `architecture_evidence` | PK `id`; FK `version_id` (`CASCADE`) | Unique `(version_id, logical_id)` |
| `architecture_unresolved_relationships` | PK `id`; FK `version_id`, `source_entity_id` (`CASCADE`) | Unique `(version_id, logical_id)` |
| `architecture_conflicts` | PK `id`; FK `version_id` (`CASCADE`) | Unique `(version_id, logical_id)` |
| `architecture_*_evidence` (4 tables) | Composite PK `(owner_id, evidence_id)`; FKs `CASCADE` | M:N joins for entities, relationships, unresolved, conflicts |
| `graph_projection_resources` | PK `id`; FK `architecture_version_id` (`RESTRICT`), deferrable FK `active_generation_id` | Unique `(architecture_version_id, projection_type)`, 5 states (`PENDING..STALE`) |
| `graph_projection_attempts` | PK `id`; FK `resource_id` (`CASCADE`) | Partial Unique 1 active `(QUEUED\|RUNNING\|RETRYING)` per resource |
| `graph_runtime_capabilities` | Composite PK `(capability, worker_id)` | `capability IN ('reconciliation_scheduling','projection_execution')` |
| `search_resources` / `search_generations` / `search_publication_receipts` / `search_read_pins` | FKs `resource_id` (`CASCADE`), `generation_id` (`RESTRICT`/`CASCADE`) | 7 generation states (`PREPARING..DELETED`), PIT read-pin expiry |
| `delivery_bundles` / `delivery_work` / `delivery_attempts` / `delivery_outputs` / `delivery_discovery_state` / `delivery_runtime_capabilities` / `delivery_retry_requests` / `delivery_search_reprojections` | `RESTRICT` FKs preserving audit/fence integrity | Partial Unique 1 `is_current` work per `(bundle_id, kind, template)` and 1 `RUNNING` attempt per `work_id` |
| `diagram_resource` / `diagram_generation` / `diagram_read_pin` & `report_resource` / `report_generation` / `report_read_pin` | PostgreSQL PL/pgSQL immutability triggers | Guards against mutating sealed generations/resources (`7d4a6c2e910b`, `e3b8a1c94d2f`, `f4c6b8d2a901`) |

---

## 13. Deployment & Network Topology (Fig 7.1)

| Component | Runtime / Image | Internal / Host Port | Volumes / Storage | Healthcheck / Supervision | Status |
|---|---|---|---|---|---|
| **React Frontend** | Vite 8 (`npm run dev` / `dist`) | `:3000` (dev proxy `/api` -> `:5000`) | Static `frontend/dist/` | `vite build` | **IMPLEMENTED** |
| **Express Gateway** | Node.js 24 (`express/src/server.js`) | `:5000` (`PORT`) | `express/data/storage` (`STORAGE_ROOT`) | `GET /api/v1/health` | **IMPLEMENTED** |
| **FastAPI Engine** | Python 3.14 / Uvicorn (`backend.api.app:app`) | `:8000` | Read-only via Express Internal API | `GET /api/v1/health`, `/health/graph` | **IMPLEMENTED** |
| **Celery Analysis Worker** | `stacksense-celery-worker.service` | Consumes RabbitMQ `analysis.jobs` | Subprocess sandbox (`RLIMIT_*`, `seccomp`) | systemd `Restart=always` | **CONFIGURED** |
| **Celery Beat** | `stacksense-celery-beat.service` | Schedules to RabbitMQ | `~/.local/state/stacksense/celerybeat-schedule` | systemd `Restart=always` | **CONFIGURED** |
| **Celery Graph Workers** | `stacksense-celery-graph-worker.service` & `...-projection-worker.service` | `graph.maintenance` & `graph.projections` | None | systemd `Restart=always` | **CONFIGURED** |
| **PostgreSQL 16** | `postgres:16` (`stacksense-postgres`) | `5432` -> `5434` | `stacksense_postgres_data` | `pg_isready -U postgres -d stacksense` | **CONFIGURED** |
| **RabbitMQ 3.13** | `rabbitmq:3.13-management` (`stacksense-rabbitmq`) | `5672` (AMQP), `15672` (UI) | `stacksense_rabbitmq_data` | `rabbitmq-diagnostics check_port_connectivity` | **CONFIGURED** |
| **Neo4j 5.26.33** | `neo4j:5.26.33-community` (`stacksense-neo4j`) | `127.0.0.1:7474` / `7687` | `stacksense_neo4j_data` | `wget http://localhost:7474` | **CONFIGURED** |
| **Elasticsearch 9.5.6** | `elasticsearch:9.5.6` (`stacksense-elasticsearch`) | `127.0.0.1:9200` (TLS) | `stacksense_elasticsearch_data`, `stacksense_search_state` | `curl --cacert ca.crt https://localhost:9200/_cluster/health` | **CONFIGURED** |
| **Kibana 9.5.6** | `kibana:9.5.6` (`stacksense-kibana`) | `127.0.0.1:5601` | `stacksense_kibana_config`, `stacksense_kibana_data` | `curl http://localhost:5601/api/status` | **CONFIGURED** |
| **MongoDB** | External / Local (`MONGODB_URI`) | `:27017` | Local Mongo data dir | Mongoose `serverSelectionTimeoutMS: 5000` | **NOT IN COMPOSE** |
| **Reverse Proxy (Nginx)** | Documented only | `:80`/`:443` | N/A | N/A | **NOT IMPLEMENTED** |

---

## 14. Complete API Catalog (Fig A1.1 – Fig A1.3)

All browser-facing endpoints are mounted under `/api/v1` in `express/src/routes/index.js`. Error envelope: `{ "error": { "code": string, "message": string, "details": object } }`. (See **Appendix A** for the full per-route matrix including Query/Param validation and error codes.)

- **Fig A1.1 (Auth, Users, Projects, Access, Repositories, Ingestions):**
  - `POST /api/v1/auth/{register,login,refresh,logout}`, `GET /api/v1/auth/me`, `GET /api/v1/users/lookup`
  - `POST/GET /api/v1/projects`, `GET/PATCH/DELETE /api/v1/projects/:projectId`
  - `POST/GET /api/v1/projects/:projectId/access`, `PATCH/DELETE /api/v1/projects/:projectId/access/:userId`
  - `POST/GET /api/v1/projects/:projectId/repositories`, `GET/PATCH/DELETE /api/v1/projects/:projectId/repositories/:repositoryId`
  - `POST .../ingestions`, `POST .../ingestions/upload`, `GET .../ingestions[/:ingestionId]`, `GET .../revisions[/:revisionId[/artifacts]]`
- **Fig A1.2 (Analyses, SSE, Architecture, Diagrams, Graph):**
  - `POST/GET /api/v1/analyses`, `GET /api/v1/analyses/:analysisId[/{cancel,events,diagnostics,architecture}]`
  - `GET /api/v1/architecture-versions/:versionId[/{entities[/:entityId],relationships,evidence,unresolved,conflicts}]`
  - `GET /api/v1/architecture-versions/:versionId/diagrams[/:template[/{local-spec,local-preview,generations[/:genId/{spec,layout,view,members,export}]}]]` (also `POST .../local-spec`, `POST .../view`)
  - `GET /api/v1/architecture-versions/:versionId/graph/{status,window,paths,nodes/:entityId[/{neighborhood,dependencies,dependents,containment}]}`, `POST .../graph/rebuild`, `GET /api/v1/health/graph/query`
- **Fig A1.3 (Delivery, Search, Knowledge, Reports):**
  - `GET /api/v1/architecture-versions/:versionId/delivery`, `POST .../delivery/retry`
  - `GET /api/v1/architecture-versions/:versionId/search[/status]`, `POST .../search/rebuild`
  - `POST /api/v1/architecture-versions/:versionId/knowledge/{query,context}`, `GET .../knowledge/evidence`
  - `GET /api/v1/architecture-versions/:versionId/reports[/:reportId[/generations[/:generationId[/download]]]]` (streams `application/pdf` with SHA-256 `Content-Digest` verification).

**Screenshot Prerequisites (A1.1–A1.3):** Zero Postman/Insomnia collections or screenshots exist in the repo. To capture genuine screenshots, start MongoDB (`:27017`), Docker Compose (`postgres`, `rabbitmq`, `neo4j`, `elasticsearch`), Express (`:5000`), FastAPI (`:8000`), and Celery workers (`analysis.jobs`, `graph.*`); register a test user; ingest a repository; run an analysis; and execute requests in Insomnia/Postman with `Authorization: Bearer <redacted>`.

---

## 15. UI Screenshot Inventory (Fig A2.1 – Fig A2.3)

| Figure | Target Views & Exact Routes (`frontend/src/App.jsx`) | Components | Current Availability |
|---|---|---|---|
| **Fig A2.1** | Landing (`/`), Login (`#/login`), Signup (`#/signup`), Projects (`#/projects`), Collaborators Modal | `LandingPage`, `AuthPage`, `ProjectsDashboardPage`, `ProjectMembersModal` | **IMPLEMENTED** — launchable with Express + MongoDB running. |
| **Fig A2.2** | Analysis Detail (`#/projects/:p/repositories/:r/analyses/:a`), Intelligence Workspace (`.../architecture/:v/intelligence?tab=diagrams`) | `AnalysisDetailPage`, `AnalysisProgress`, `RepositoryIntelligencePage`, `OverviewCanvas`, `DiagramCanvas`, `ArchitectureEntityBrowser`, `LocalDiagramInspector` | **IMPLEMENTED** — requires Express + FastAPI + Postgres + Celery + `STACKSENSE_LOCAL_DIAGRAMS=true` (for local-spec) or `DIAGRAM_ENABLED=true`. |
| **Fig A2.3** | Graph Explorer (`.../architecture/:v/graph`), PDF Report (`.../intelligence?tab=reports` -> `/download`) | `ArchitectureExplorerPage`, `GraphCanvas`, `GraphInspector`, `ReportPanel`, `reports/pdf.py` | **IMPLEMENTED** — Graph Explorer requires `GRAPH_PROJECTION_DISPATCH_ENABLED=true` + Neo4j + graph workers; PDF requires `REPORT_ENABLED=true` + `DELIVERY_DISPATCH_ENABLED=true`. |

**Representative Target (from `PROJECT_CONTEXT.md:33-34`):** Self-analysis of `StackSense` (558 entities / 2,035 relationships) or `Data Dazzle` (150 entities / 371 relationships), plus 4 reference diagram PNGs at repo root (`stacksense_*_reference.png`).

---

## 16. Graph, Search, Report & Monitoring Inventory

- **Neo4j Graph (`backend/platform/graph/`):** Projects `:ProjectionManifest`, `:ArchitectureEntity`, and `[:ARCH_RELATIONSHIP]` (`projection_store.py:33,109,128`); enforces backend query caps (`max_depth=5`, `max_nodes=500`, `max_edges=1000`, `max_paths=25`, `max_timeout=5.0s` in `.env.example:62-73`) and HMAC-signed cursors (`GRAPH_QUERY_CURSOR_SECRET_KEY`).
- **Elasticsearch Search & Retrieval (`backend/platform/knowledge/`):** Concrete generation-pinned indices (`es_backend.py:3-4`), `SearchBudgets` deadline/bulk/PIT limits, controlled retrieval policies (`RETRIEVAL_POLICY_JSON`).
- **ReportLab PDF (`backend/platform/reports/pdf.py`):** Provider-free `DeterministicCanvas(invariant=1, pageCompression=1)` using pinned `DejaVuSans.ttf` / `DejaVuSans-Bold.ttf` SHA-256 verified fonts (`L39-60`).
- **Implemented Monitoring vs. Planned:**
  - **IMPLEMENTED:** `backend/platform/logging.py` (`StreamHandler` stdout), `X-Correlation-Id` propagation, `analysis_events` & `analysis_diagnostics` in PostgreSQL, `GET /api/v1/health` (Express & FastAPI), `GET /api/v1/system/database`, `GET /api/v1/health/graph`, `GET /api/v1/health/graph/query`, `_audit_graph_operation` (`graph.py:159`), Kibana (`5601`), RabbitMQ Management (`15672`), Neo4j Browser (`7474`).
  - **NOT IMPLEMENTED:** Prometheus, Grafana, OpenTelemetry, automated alerting webhooks/PagerDuty.

---

## 17. Complete Relationship Catalog (Cross-System & Canonical)

- **System-Level Edges (Implemented):**
  - `React SPA -> Express Gateway` (`HTTP/SSE/Binary`, `Bearer JWT`)
  - `Express Gateway -> MongoDB` (`Mongoose CRUD`, `auth/projects/repos/ingestions`)
  - `Express Gateway -> CAS Storage` (`Stream R/W`, `SHA-256`)
  - `Express Gateway -> GitHub` (`HTTPS GET`, `tar.gz` acquisition)
  - `Express Gateway -> FastAPI` (`HTTP/SSE`, `X-Service-Token` + `X-Actor-*` + `X-Project-Id`)
  - `FastAPI / Celery Worker -> Express Internal API` (`HTTP GET`, `X-Service-Token`)
  - `FastAPI / Celery Worker -> PostgreSQL 16` (`SQLAlchemy/psycopg`, `ACID state`)
  - `FastAPI / Beat -> RabbitMQ -> Celery Workers` (`AMQP`, `analysis.jobs`, `graph.projections`, `graph.maintenance`)
  - `Graph Worker / FastAPI -> Neo4j 5.26` (`Bolt`, `Cypher MERGE/MATCH`)
  - `Knowledge Worker / FastAPI -> Elasticsearch 9.5` (`HTTPS TLS`, `Bulk/Search/PIT`)
- **Canonical Architecture Relationship Kinds (`backend/platform/analysis/architecture/model.py:78-91`):**
  `contains`, `depends_on`, `imports`, `calls`, `exposes`, `consumes`, `produces`, `connects_to`, `persists_to`, `uses`, `extends`, `implements`, `routes_to` (with statuses `confirmed`, `supported`, `inferred`, `unresolved`, `conflicting`).

---

## 18. Nineteen-Figure Source Coverage Matrix

| Fig | Title | Primary Source Files | Readiness & Missing / Manual Dependencies |
|---|---|---|---|
| **Fig 4.1** | System Context (C4 L1) | `App.jsx`, `apiClient.js`, `routes/index.js`, `ADR-0001`, `compose.yml` | **Ready** (diagram generation only). |
| **Fig 4.2** | High-Level Architecture | `express/src/`, `backend/api/`, `backend/worker/`, `frontend/src/` | **Ready** (note disabled P5 flags in `.env.example`). |
| **Fig 5.1** | Use Case Diagram | `projectRoles.js`, `projectAuthorization.js`, `dependencies.py`, `celery_app.py` | **Ready**. |
| **Fig 5.2** | DFD Level 0 | `routes/index.js`, `apiClient.js`, `ADR-0001` | **Ready**. |
| **Fig 5.3** | DFD Level 1 | `ingestionService.js`, `tasks.py`, `ir/service.py`, `builder.py`, `graph_tasks.py`, `diagrams/`, `reports/` | **Ready**. |
| **Fig 5.4** | Component Diagram | `express/src/`, `backend/platform/`, `backend/worker/`, `frontend/src/` | **Ready**. |
| **Fig 5.5** | Class / Domain Model | `express/src/models/*.js`, `lifecycle_model.py`, `architecture/persistence.py` | **Ready**. |
| **Fig 5.6** | Analysis Activity Pipeline | `constants.py`, `tasks.py`, `executor.py`, `sandbox.py`, `ir/service.py`, `builder.py` | **Ready**. |
| **Fig 5.7** | Analysis & SSE Sequence | `analysisController.js`, `analysisGatewayService.js`, `analyses.py`, `tasks.py`, `useAnalysisLiveStatus.js` | **Ready**. |
| **Fig 5.8** | Auth & Ingestion Sequence | `authService.js`, `passwordService.js`, `tokenService.js`, `ingestionService.js`, `archiveExtractor.js` | **Ready**. |
| **Fig 6.1** | MongoDB ER Diagram | `express/src/models/*.js` (all 8 models) | **Ready**. |
| **Fig 6.2** | PostgreSQL ER Diagram | `backend/infra/migrations/versions/*.py`, `lifecycle_model.py`, `architecture/persistence.py`, `graph/persistence.py`, `knowledge/persistence.py`, `delivery/persistence.py` | **Ready**. |
| **Fig 7.1** | Network & Deployment Topology | `compose.yml`, `infra/docker/*.yml`, `ops/systemd/*.service`, `vite.config.js` | **Ready** (clearly mark MongoDB as external & Nginx as planned). |
| **Fig A1.1** | API Screenshots: Auth/Proj/Repo | `authRoutes.js`, `projectRoutes.js`, `repositoryRoutes.js`, `ingestionRoutes.js` | **Manual Screenshot Required** (no Postman/Insomnia in repo). |
| **Fig A1.2** | API Screenshots: Analysis/Diag/Graph | `analysisRoutes.js`, `architectureRoutes.js`, `graphRoutes.js`, `intelligenceRoutes.js` | **Manual Screenshot Required**. |
| **Fig A1.3** | API Screenshots: Knowledge & PDF | `intelligenceRoutes.js`, `knowledge.py`, `retrieval.py`, `reports.py` | **Manual Screenshot Required** (requires P5 flags enabled). |
| **Fig A2.1** | UI Screenshots: Landing/Auth/Dash | `LandingPage.jsx`, `AuthPage.jsx`, `ProjectsDashboardPage.jsx`, `ProjectMembersModal.jsx` | **Manual Screenshot Required** (live browser capture). |
| **Fig A2.2** | UI Screenshots: Analysis & Diagrams | `AnalysisDetailPage.jsx`, `RepositoryIntelligencePage.jsx`, `OverviewCanvas.jsx`, `ArchitectureEntityBrowser.jsx` | **Manual Screenshot Required** (4 reference PNGs exist at root). |
| **Fig A2.3** | UI Screenshots: Graph & PDF Report | `ArchitectureExplorerPage.jsx`, `ReportPanel`, `reports/pdf.py` | **Manual Screenshot Required** (requires Neo4j + `REPORT_ENABLED=true`). |

---

## 19. Unresolved Facts, Conflicts & Limitations

1. **Uncommitted `feature_mannan` Changes:** Diagram/Overview/EntityBrowser/Projection enhancements are uncommitted in the working tree; diagram generators should treat current working tree as source of truth while noting this state.
2. **Feature-Flagged P5 Subsystems:** Delivery, Search, Retrieval, Diagrams, and Reports require explicit JSON runtime/policy/deployment env vars (`DELIVERY_RUNTIME_JSON`, `SEARCH_DEPLOYMENT_JSON`, `DIAGRAM_DEPLOYMENT_JSON`, `REPORT_DEPLOYMENT_JSON`, etc.) which are empty in `.env.example`.
3. **Production Topology:** No production Kubernetes manifests, Terraform, or Nginx TLS configs exist in the repo; production scaling/failover remains **DOCUMENTED** rather than **CONFIGURED**.
4. **Representative Screenshot Data:** Local `data/storage/` contains ingested blobs, but exact live project/version IDs for final screenshots depend on the owner's running database state.

---

## 20. Owner-Input Checklist

Only the following items cannot be determined from the repository and require project-owner confirmation:
1. **Production / Staging Hosting Details:** Cloud provider, reverse proxy (Nginx/ALB), managed MongoDB/PostgreSQL endpoints, and TLS termination setup for Fig 7.1's production callout.
2. **P5 Runtime Configs for Live Captures:** Approved local/demo values for `DIAGRAM_DEPLOYMENT_JSON`, `REPORT_DEPLOYMENT_JSON`, `SEARCH_DEPLOYMENT_JSON`, and `DELIVERY_*_JSON` (or confirmation to use `STACKSENSE_LOCAL_DIAGRAMS=true` for Fig A2.2).
3. **Representative Account & Repository:** Which test user, project, repository (`StackSense` vs `Data Dazzle`), and `versionId` to feature in Fig A1.1–A1.3 and Fig A2.1–A2.3.
4. **External Postman/Insomnia Workspace:** Whether you have an existing local Insomnia/Postman collection (as seen in the older backend report) to re-run for Fig A1.1–A1.3.
5. **University / Figure Constraints:** Preferred diagramming style (Mermaid/PlantUML/Draw.io) and max image dimensions for insertion into `StackSense_System_Design_Case_Study.docx`.

---

## Appendix A — Complete Express `/api/v1` Route Matrix

| Method & Path (`express/src/routes/`) | Auth & RBAC | Controller Handler |
|---|---|---|
| `GET /api/v1/health` (`index.js:17`) | Public | Inline `{ status: 'ok', service: 'stacksense-express' }` |
| `GET /api/v1/health/graph/query` (`graphHealthRoutes.js:14`) | `authenticate` | `graphController.getQueryHealth` |
| `POST /api/v1/auth/register` (`authRoutes.js:19`) | Public | `authController.register` (`201`) |
| `POST /api/v1/auth/login` (`authRoutes.js:28`) | Public | `authController.login` (`200`) |
| `POST /api/v1/auth/refresh` (`authRoutes.js:37`) | Public | `authController.refresh` (`200`) |
| `POST /api/v1/auth/logout` (`authRoutes.js:45`) | Public | `authController.logout` (`204`) |
| `GET /api/v1/auth/me` (`authRoutes.js:54`) | `authenticate` | `authController.me` (`200`) |
| `GET /api/v1/users/lookup` (`userDirectoryRoutes.js:9`) | `authenticate` | `userDirectoryController.lookupByUsername` (`200`) |
| `GET /api/v1/internal/projects/:p/repositories/:r/revisions/:rev/manifest` (`internalAnalysisSourceRoutes.js:9`) | `X-Service-Token` | `internalAnalysisSourceController.getManifest` |
| `GET /api/v1/internal/projects/:p/repositories/:r/revisions/:rev/artifacts/:a/content` (`internalAnalysisSourceRoutes.js:13`) | `X-Service-Token` | `internalAnalysisSourceController.getArtifactContent` |
| `POST /api/v1/projects` (`projectRoutes.js:25`) | `authenticate` | `projectController.createProject` (`201`, creator=`owner`) |
| `GET /api/v1/projects` (`projectRoutes.js:26`) | `authenticate` | `projectController.listProjects` |
| `GET /api/v1/projects/:projectId` (`projectRoutes.js:29`) | `requireAccess` | `projectController.getProject` |
| `PATCH /api/v1/projects/:projectId` (`projectRoutes.js:30`) | `requireUpdateAccess` | `projectController.updateProject` |
| `DELETE /api/v1/projects/:projectId` (`projectRoutes.js:31`) | `requireDeleteAccess` | `projectController.deleteProject` |
| `POST /api/v1/projects/:projectId/access` (`projectAccessRoutes.js:16`) | `requireManageAccess` | `projectAccessController.grantAccess` |
| `GET /api/v1/projects/:projectId/access` (`projectAccessRoutes.js:17`) | `requireAccess` | `projectAccessController.listProjectAccess` |
| `PATCH /api/v1/projects/:projectId/access/:userId` (`projectAccessRoutes.js:20`) | `requireManageOtherUserAccess` | `projectAccessController.changeRole` |
| `DELETE /api/v1/projects/:projectId/access/:userId` (`projectAccessRoutes.js:21`) | `requireManageOtherUserAccess` | `projectAccessController.revokeAccess` |
| `POST /api/v1/projects/:projectId/repositories` (`repositoryRoutes.js:13`) | `requireCreateAccess` | `repositoryController.registerRepository` |
| `GET /api/v1/projects/:projectId/repositories` (`repositoryRoutes.js:14`) | `requireAccess` | `repositoryController.listRepositories` |
| `GET/PATCH/DELETE /api/v1/projects/:projectId/repositories/:repositoryId` (`repositoryRoutes.js:17-24`) | `requireAccess` / `Update` / `Delete` | `repositoryController.{get,update,delete}Repository` |
| `POST .../ingestions` & `POST .../ingestions/upload` (`ingestionRoutes.js:15,22`) | `requireCreateAccess` | `ingestionController.{triggerIngestion,uploadAndIngest}` |
| `GET .../ingestions[/:ingestionId]` & `GET .../revisions[/:revisionId[/artifacts]]` (`ingestionRoutes.js:29-58`) | `requireAccess` | `ingestionController.{get,list}Ingestions`, `{get,list}Revisions`, `listArtifacts` |
| `POST /api/v1/analyses` & `POST /api/v1/analyses/:id/cancel` (`analysisRoutes.js:25,58`) | `requireCreateAccess` | `analysisController.{createAnalysis,cancelAnalysis}` |
| `GET /api/v1/analyses[/:id[/{events,diagnostics,architecture}]]` (`analysisRoutes.js:37-91`) | `requireAccess` | `analysisController.{listAnalyses,getAnalysis,streamEvents,listDiagnostics,getAnalysisArchitecture}` |
| `GET /api/v1/architecture-versions/:vId[/{entities[/:eId],relationships,evidence,unresolved,conflicts}]` (`architectureRoutes.js:21-82`) | `requireAccess` | `architectureController.*` |
| `GET /api/v1/architecture-versions/:vId/graph/{status,window,paths,nodes/:eId[/{neighborhood,dependencies,dependents,containment}]}` (`graphRoutes.js:27-119`) | `requireAccess` | `graphController.*` |
| `POST /api/v1/architecture-versions/:vId/graph/rebuild` (`graphRoutes.js:38`) | `requireManageAccess` | `graphController.requestRebuild` |
| `POST /api/v1/architecture-versions/:vId/{delivery/retry,search/rebuild}` (`intelligenceRoutes.js:43,74`) | `requireManageAccess` | `intelligenceController.{retryDelivery,rebuildSearch}` |
| `GET/POST /api/v1/architecture-versions/:vId/{delivery,search*,knowledge*,diagrams*,reports*}` (`intelligenceRoutes.js:33-279`) | `requireAccess` | `intelligenceController.*` |
