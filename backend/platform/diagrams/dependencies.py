"""Application composition only; no implicit dispatch or insecure store fallback."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

if sys.platform != "win32":
    import pwd
else:
    pwd = None  # type: ignore[assignment]

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from backend.platform.analysis.architecture.dto import ArchitectureVersionResponse
from backend.platform.delivery.contracts import (
    DiagramTemplate,
    HandlerProfile,
    ProducerProfile,
    WorkKind,
    WorkSlot,
)
from backend.platform.delivery.registry import HandlerRegistration
from backend.platform.diagrams import artifacts
from backend.platform.diagrams.artifacts import (
    CandidateArtifactWriter,
    LocalGeneratedArtifactStore,
    PortableCandidateWriter,
)
from backend.platform.diagrams.configuration import DiagramLimits, DiagramRuntimeConfig
from backend.platform.diagrams.contracts import PreparedDiagram
from backend.platform.diagrams.fonts import DiagramFonts
from backend.platform.diagrams.layout import (
    ElkLayoutEngine,
    LockedFile,
    RuntimeAssetLock,
    create_layout_profile,
    verify_installation,
)
from backend.platform.diagrams.linux_runtime import delegation_root, protected_regular
from backend.platform.diagrams.local_layout import LocalLayoutEngine
from backend.platform.diagrams.presentation import PRESENTATION_FINGERPRINT
from backend.platform.diagrams.query import (
    DiagramSourceAdapter,
    SourceBudget,
    canonical_read_source,
)
from backend.platform.diagrams.repository import (
    DatabaseReadAuthority,
    DiagramPublicationPort,
    DiagramRepository,
)
from backend.platform.diagrams.service import (
    DiagramReader,
    DiagramService,
    DiagramWorkHandler,
)


@dataclass(frozen=True, slots=True)
class _PortableRuntimeLock:
    files: tuple[LockedFile, ...]


def _portable_runtime_lock() -> _PortableRuntimeLock:
    runtime_dir = Path(__file__).resolve().parent / "layout_runtime"
    helper = runtime_dir / "local_elk_layout.mjs"
    elk_candidates = (
        runtime_dir / "node_modules" / "elkjs" / "lib" / "elk.bundled.js",
        Path(__file__).resolve().parents[3]
        / "frontend"
        / "node_modules"
        / "elkjs"
        / "lib"
        / "elk.bundled.js",
    )
    elk_bundle = next((p for p in elk_candidates if p.is_file()), None)
    if not helper.is_file() or elk_bundle is None:
        raise ValueError("diagram_runtime_unavailable")
    return _PortableRuntimeLock(
        files=(
            LockedFile(
                path="layout_runtime/local_elk_layout.mjs",
                sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),
            ),
            LockedFile(
                path="elkjs/lib/elk.bundled.js",
                sha256=hashlib.sha256(elk_bundle.read_bytes()).hexdigest(),
            ),
        )
    )


def _storage_preflight() -> None:
    """Fail closed; a proof installation must never announce production capability."""
    if pwd is None:
        raise ValueError("diagram_store_unavailable")
    root = Path("/opt/stacksense/diagram-artifacts")
    if any(
        (root / "deployment" / name).exists()
        for name in (
            "proof-enabled",
            "seal-fault-cases.json",
        )
    ):
        raise ValueError("diagram_store_unavailable")
    protected_regular(root / "seal-generation")
    worker, owner = (
        pwd.getpwnam("stacksense-worker"),
        pwd.getpwnam("stacksense-artifacts"),
    )
    if os.geteuid() != worker.pw_uid or owner.pw_uid in (0, worker.pw_uid):
        raise ValueError("diagram_store_unavailable")
    for name in ("sealed", "staging", "locks"):
        path = artifacts.STORE_ROOT / name
        info = path.lstat()
        expected = worker.pw_uid if name == "staging" else owner.pw_uid
        if (
            path.is_symlink()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != expected
            or info.st_mode & 0o022
        ):
            raise ValueError("diagram_store_unavailable")
    if not os.access(artifacts.STORE_ROOT / "staging", os.W_OK) or os.access(
        artifacts.STORE_ROOT / "sealed", os.W_OK
    ):
        raise ValueError("diagram_store_unavailable")


def configured_diagram_registrations() -> tuple[HandlerRegistration, ...]:
    from backend.platform.config import get_settings
    from backend.platform.dependency_injection import (
        get_database_settings,
    )

    settings = get_settings()
    if (
        not settings.diagram_enabled
        or not settings.diagram_operational_approval
        or settings.diagram_deployment_json is None
    ):
        return ()
    config = DiagramRuntimeConfig.model_validate_json(
        settings.diagram_deployment_json.get_secret_value()
    )
    if not config.enabled:
        return ()
    portable = settings.diagram_runtime_mode == "portable"
    if portable:
        if not settings.diagram_artifact_root:
            raise ValueError("diagram_store_unavailable")
        lock: RuntimeAssetLock = _portable_runtime_lock()
        writer: CandidateArtifactWriter | PortableCandidateWriter = (
            PortableCandidateWriter(settings.diagram_artifact_root)
        )
    else:
        # No partial registration: all prerequisites and profiles must validate first.
        lock = verify_installation()
        delegation_root()
        _storage_preflight()
        writer = CandidateArtifactWriter()
    fonts = DiagramFonts()
    try:
        font_digest = fonts.manifest_digest()
    finally:
        fonts.close()
    fingerprint = config.fingerprint(
        {
            **{f.path: f.sha256 for f in lock.files},
            "font_manifest": font_digest,
            # M1 keys work to this fingerprint. Bumping it creates a fenced
            # successor generation through the existing delivery lifecycle.
            "diagram_presentation": PRESENTATION_FINGERPRINT,
        }
    )
    limits = config.operational_limits
    database_url = get_database_settings().database_url.get_secret_value()
    # M4 owns these short metadata checkouts; bound connection acquisition too.
    metadata_engine = create_engine(
        make_url(database_url).set(drivername="postgresql+psycopg"),
        poolclass=NullPool,
        connect_args={"connect_timeout": limits.lock_seconds},
    )
    repository = DiagramRepository(metadata_engine)

    def source(budget: SourceBudget) -> AbstractContextManager[DiagramSourceAdapter]:
        return canonical_read_source(database_url, budget)

    registrations = []
    for template in DiagramTemplate:
        binding = HandlerProfile(
            slot=WorkSlot(kind=WorkKind.DIAGRAM, template=template),
            profile=ProducerProfile(
                producer_id="stacksense.diagrams",
                producer_version="1.0.0",
                generator_version="1.0.0",
                output_schema_version="1.0.0",
                configuration_fingerprint=fingerprint,
            ),
        )
        name = {
            DiagramTemplate.OVERVIEW: "system_overview_v2",
            DiagramTemplate.COMPONENT: "component_architecture_v2",
            DiagramTemplate.DEPENDENCY: "dependency_map_v2",
            DiagramTemplate.DATA_FLOW: "data_flow_v2",
        }[template]
        layout_engine: ElkLayoutEngine | LocalLayoutEngine = (
            LocalLayoutEngine(limits)
            if portable
            else ElkLayoutEngine(limits, font_manifest_digest=font_digest)
        )
        registrations.append(
            HandlerRegistration(
                binding=binding,
                publication_factory=DiagramPublicationPort,
                handler=DiagramWorkHandler(
                    binding=binding,
                    repository=repository,
                    source=source,
                    layout=layout_engine,
                    profile=create_layout_profile(name, lock, font_digest),
                    limits=limits,
                    writer=writer,
                ),
            )
        )
    return tuple(registrations)


def get_diagram_reader() -> DiagramReader:
    """Trusted report consumer factory; B4 provides authorized actor-scoped reads."""
    from backend.platform.config import get_settings
    from backend.platform.dependency_injection import get_database_engine

    settings = get_settings()
    raw = settings.diagram_deployment_json
    if raw is None:
        raise ValueError("diagram_store_unavailable")
    config = DiagramRuntimeConfig.model_validate_json(raw.get_secret_value())
    limits = config.operational_limits
    return DiagramReader(
        LocalGeneratedArtifactStore(
            DatabaseReadAuthority(get_database_engine(), limits, actor_id=None),
            limits,
            store_root=settings.diagram_artifact_root,
        ),
        limits,
    )


def get_diagram_limits() -> DiagramLimits:
    from backend.platform.config import get_settings
    from backend.platform.diagrams.configuration import DiagramLimits

    raw = get_settings().diagram_deployment_json
    if raw is None or not raw.get_secret_value():
        return DiagramLimits()
    try:
        return DiagramRuntimeConfig.model_validate_json(
            raw.get_secret_value()
        ).operational_limits
    except ValueError as exc:
        raise ValueError("diagram_runtime_unavailable") from exc


def get_diagram_service(actor_id: UUID) -> DiagramService:
    """Read composition is independent of new-work capability and Node startup."""
    from backend.platform.config import get_settings
    from backend.platform.dependency_injection import (
        get_database_settings,
    )
    from backend.platform.diagrams.cursors import CursorSigner
    from backend.platform.diagrams.repository import DiagramQueryRepository

    settings = get_settings()
    raw = settings.diagram_deployment_json
    if raw is None:
        raise ValueError("diagram_store_unavailable")
    try:
        config = DiagramRuntimeConfig.model_validate_json(raw.get_secret_value())
    except ValueError as exc:
        raise ValueError("diagram_runtime_unavailable") from exc
    limits = config.operational_limits
    url = get_database_settings().database_url.get_secret_value()
    engine = create_engine(
        make_url(url).set(drivername="postgresql+psycopg"),
        poolclass=NullPool,
        connect_args={"connect_timeout": limits.lock_seconds},
    )

    def source(budget: SourceBudget) -> AbstractContextManager[DiagramSourceAdapter]:
        return canonical_read_source(url, budget)

    def layout(base: PreparedDiagram) -> ElkLayoutEngine | LocalLayoutEngine:
        portable = settings.diagram_runtime_mode == "portable"
        if portable:
            lock: RuntimeAssetLock = _portable_runtime_lock()
        else:
            lock = verify_installation()
            delegation_root()
        with_fonts = DiagramFonts()
        try:
            font_digest = with_fonts.manifest_digest()
        finally:
            with_fonts.close()
        expected = create_layout_profile(base.layout.profile.id, lock, font_digest)
        if expected != base.layout.profile:
            raise ValueError("diagram_runtime_unavailable")
        if portable:
            return LocalLayoutEngine(limits)
        return ElkLayoutEngine(limits, font_manifest_digest=font_digest)

    return DiagramService(
        DiagramQueryRepository(engine),
        DiagramReader(
            LocalGeneratedArtifactStore(
                DatabaseReadAuthority(engine, limits, actor_id=actor_id, purpose="api"),
                limits,
                store_root=settings.diagram_artifact_root,
            ),
            limits,
        ),
        limits,
        CursorSigner(
            config.cursor_key_id, config.cursor_secret, limits.cursor_ttl_seconds
        ),
        source,
        layout,
    )


def get_diagram_version_reader() -> (
    Callable[[UUID, UUID, float], ArchitectureVersionResponse]
):
    """Lazy public canonical header reader with an owned, cancellable session."""
    from backend.platform.dependency_injection import get_database_settings

    limits = get_diagram_limits()
    url = get_database_settings().database_url.get_secret_value()

    def read(
        version: UUID, project: UUID, deadline: float
    ) -> ArchitectureVersionResponse:
        budget = SourceBudget(limits, deadline, lambda: None)
        with canonical_read_source(url, budget) as source:
            return source.version(version, project, budget)

    return read
