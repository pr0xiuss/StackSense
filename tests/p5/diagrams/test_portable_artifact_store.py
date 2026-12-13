"""Portable artifact store, profile config, and preflight tests (Linux & Windows)."""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from backend.platform.config import Settings
from backend.platform.delivery.contracts import (
    ArtifactReference,
    AttemptIdentity,
    DiagramTemplate,
    HandlerProfile,
    OutputDigests,
    ProducerProfile,
    VersionScope,
    WorkIdentity,
    WorkKind,
    WorkSlot,
)
from backend.platform.diagrams.artifact_contracts import SealRequest
from backend.platform.diagrams.artifacts import (
    LocalGeneratedArtifactStore,
    PortableCandidateWriter,
    resolve_store_root,
)
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.contracts import (
    DiagramArtifactManifest,
    MemberDescriptor,
)
from backend.platform.diagrams.deployment.preflight import inspect as preflight_inspect
from backend.platform.diagrams.model import canonical_bytes, visual_id
from backend.platform.diagrams.profiles import generate_profile_env


class _StubReadAuthority:
    def __init__(self, manifest: DiagramArtifactManifest) -> None:
        self.manifest = manifest
        self.pin_calls = 0

    @contextmanager
    def pinned(self, scope: VersionScope, reference: ArtifactReference):
        self.pin_calls += 1
        yield self.manifest

    def recheck(self, scope: VersionScope, reference: ArtifactReference) -> None:
        return None


def _make_scope() -> VersionScope:
    return VersionScope(
        project_id=UUID(int=1),
        repository_id=UUID(int=2),
        analysis_id=UUID(int=3),
        snapshot_id=UUID(int=4),
        architecture_version_id=UUID(int=5),
        sequence_number=1,
        canonical_digest="a" * 64,
        architecture_schema_version="1.0.0",
        ir_schema_version="1.0.0",
        published_at=datetime.now(UTC),
        source_contract_version="1.0.0",
        analyzer_version="1.0.0",
        configuration_fingerprint="f" * 64,
    )


def _build_artifact_bundle(
    generation_id: UUID,
    *,
    svg_payload: bytes = b"<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>",
) -> tuple[
    VersionScope,
    ArtifactReference,
    DiagramArtifactManifest,
    SealRequest,
    bytes,
    dict[str, bytes],
]:
    scope = _make_scope()
    binding = HandlerProfile(
        slot=WorkSlot(kind=WorkKind.DIAGRAM, template=DiagramTemplate.OVERVIEW),
        profile=ProducerProfile(
            producer_id="stacksense.diagrams",
            producer_version="1.0.0",
            generator_version="1.0.0",
            output_schema_version="1.0.0",
            configuration_fingerprint="f" * 64,
        ),
    )
    payloads: dict[str, bytes] = {
        "layout": canonical_bytes({"width": 100, "height": 100}),
        "members": canonical_bytes({"groups": []}),
        "spec": canonical_bytes({"template": "system_overview", "nodes": []}),
        "svg": svg_payload,
    }
    file_names = {
        "layout": "layout.json",
        "members": "members.json",
        "spec": "spec.json",
        "svg": "scene.svg",
    }
    manifest_members = tuple(
        MemberDescriptor(
            member=member,  # type: ignore[arg-type]
            file_name=file_names[member],  # type: ignore[arg-type]
            media_type="image/svg+xml" if member == "svg" else "application/json",
            schema_version="1.0.0",
            size_bytes=len(payloads[member]),
            sha256=hashlib.sha256(payloads[member]).hexdigest(),
        )
        for member in ("layout", "members", "spec", "svg")
    )
    input_fp = "e" * 64
    diagram_id = visual_id("id", (scope, DiagramTemplate.OVERVIEW))
    manifest = DiagramArtifactManifest(
        artifact_schema_version="1.0.0",
        scope=scope,
        binding=binding,
        input_fingerprint=input_fp,
        diagram_id=diagram_id,
        generation_id=generation_id,
        artifact_id=uuid4(),
        semantic_digest="b" * 64,
        layout_digest="c" * 64,
        membership_digest="d" * 64,
        export_profile="svg_paths_v1",
        members=manifest_members,
        verification_version="1.0.0",
    )
    manifest_bytes = manifest.to_bytes()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    candidate_id = uuid4()
    reference = ArtifactReference(
        scope=scope,
        binding=binding,
        input_fingerprint=input_fp,
        resource_id=uuid4(),
        candidate_id=candidate_id,
        generation_id=generation_id,
        artifact_id=manifest.artifact_id,
        size_bytes=len(manifest_bytes),
        digests=OutputDigests(
            content=manifest_sha,
            spec=manifest.semantic_digest,
            layout=manifest.layout_digest,
        ),
        sealed=True,
    )
    attempt = AttemptIdentity(
        work=WorkIdentity(
            scope=scope,
            bundle_id=uuid4(),
            work_id=uuid4(),
            run_number=1,
            binding=binding,
            bundle_fingerprint="1" * 64,
            input_fingerprint=input_fp,
        ),
        attempt_id=uuid4(),
        ordinal=1,
        fence=1,
        dispatch_epoch=uuid4(),
        candidate_id=candidate_id,
    )
    request = SealRequest(
        protocol=1,
        attempt=attempt,
        generation_id=generation_id,
        artifact_id=manifest.artifact_id,
        members=manifest_members,
        manifest_sha256=manifest_sha,
        manifest_size=len(manifest_bytes),
    )
    return scope, reference, manifest, request, manifest_bytes, payloads


def test_settings_accepts_stacksense_diagram_artifact_root(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKSENSE_DIAGRAM_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setenv("DIAGRAM_RUNTIME_MODE", "portable")
    settings = Settings(_env_file=None)
    assert settings.diagram_artifact_root == str(tmp_path / "artifacts")
    assert settings.diagram_runtime_mode == "portable"
    assert (
        resolve_store_root(settings.diagram_artifact_root)
        == (tmp_path / "artifacts").resolve()
    )


def test_portable_writer_stage_seal_verify_and_read_across_restart(tmp_path):
    store_root = tmp_path / "diagram-artifacts"
    writer = PortableCandidateWriter(store_root)
    gen_id = uuid4()
    scope, ref, manifest, req, manifest_bytes, payloads = _build_artifact_bundle(gen_id)

    writer.stage(req, manifest_bytes, payloads, deadline=1e12, checkpoint=lambda: None)
    proof = writer.seal(req, deadline=1e12, checkpoint=lambda: None)
    assert proof.manifest_sha256 == req.manifest_sha256
    writer.verify(req, deadline=1e12)

    # Staging directory is cleaned up after sealing.
    assert not (store_root / "staging" / str(gen_id)).exists()

    # Simulate process restart: instantiate a brand-new LocalGeneratedArtifactStore.
    limits = DiagramLimits()
    store = LocalGeneratedArtifactStore(
        _StubReadAuthority(manifest), limits, store_root=store_root
    )
    for member, expected in payloads.items():
        handle = store.open_exact(scope, ref, member)  # type: ignore[arg-type]
        try:
            assert handle.read(len(expected) + 64) == expected
        finally:
            handle.close()


def test_portable_writer_never_overwrites_accepted_generation(tmp_path):
    store_root = tmp_path / "diagram-artifacts"
    writer = PortableCandidateWriter(store_root)
    gen_id = uuid4()
    _s, _r, _m, req, manifest_bytes, payloads = _build_artifact_bundle(gen_id)
    writer.stage(req, manifest_bytes, payloads, deadline=1e12, checkpoint=lambda: None)
    writer.seal(req, deadline=1e12, checkpoint=lambda: None)

    # Attempting to seal a different payload under the same generation_id must fail.
    _s2, _r2, _m2, req2, manifest_bytes2, payloads2 = _build_artifact_bundle(
        gen_id, svg_payload=b"<svg><circle/></svg>"
    )
    with pytest.raises(ValueError, match="diagram_integrity_error"):
        writer.stage(
            req2, manifest_bytes2, payloads2, deadline=1e12, checkpoint=lambda: None
        )
        writer.seal(req2, deadline=1e12, checkpoint=lambda: None)


def test_portable_writer_rejects_path_traversal_and_symlinks(tmp_path):
    store_root = tmp_path / "diagram-artifacts"
    writer = PortableCandidateWriter(store_root)
    gen_id = uuid4()
    scope, ref, manifest, req, manifest_bytes, payloads = _build_artifact_bundle(gen_id)
    writer.stage(req, manifest_bytes, payloads, deadline=1e12, checkpoint=lambda: None)
    writer.seal(req, deadline=1e12, checkpoint=lambda: None)

    # Symlink in sealed directory must be rejected.
    sealed_svg = store_root / "sealed" / str(gen_id) / "scene.svg"
    os.chmod(sealed_svg.parent, 0o755)
    os.chmod(sealed_svg, 0o644)
    sealed_svg.unlink()
    evil_target = tmp_path / "secret.txt"
    evil_target.write_text("secret", encoding="utf-8")
    try:
        sealed_svg.symlink_to(evil_target)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this host")

    store = LocalGeneratedArtifactStore(
        _StubReadAuthority(manifest), DiagramLimits(), store_root=store_root
    )
    with pytest.raises((ValueError, OSError)):
        store.open_exact(scope, ref, "svg")


def test_portable_writer_cleanup_abandoned_staging_preserves_sealed(tmp_path):
    store_root = tmp_path / "diagram-artifacts"
    writer = PortableCandidateWriter(store_root)
    gen_id = uuid4()
    _s, _r, _m, req, manifest_bytes, payloads = _build_artifact_bundle(gen_id)
    writer.stage(req, manifest_bytes, payloads, deadline=1e12, checkpoint=lambda: None)
    writer.seal(req, deadline=1e12, checkpoint=lambda: None)

    abandoned = store_root / "staging" / str(uuid4())
    abandoned.mkdir(parents=True)
    (abandoned / "partial.tmp").write_bytes(b"incomplete")
    os.utime(abandoned, (1_000_000, 1_000_000))

    removed = writer.cleanup_abandoned_staging(max_age_seconds=60)
    assert removed == 1
    assert not abandoned.exists()
    assert (store_root / "sealed" / str(gen_id) / "manifest.json").is_file()


def test_portable_store_supports_concurrent_readers(tmp_path):
    store_root = tmp_path / "diagram-artifacts"
    writer = PortableCandidateWriter(store_root)
    gen_id = uuid4()
    scope, ref, manifest, req, manifest_bytes, payloads = _build_artifact_bundle(gen_id)
    writer.stage(req, manifest_bytes, payloads, deadline=1e12, checkpoint=lambda: None)
    writer.seal(req, deadline=1e12, checkpoint=lambda: None)

    store = LocalGeneratedArtifactStore(
        _StubReadAuthority(manifest), DiagramLimits(), store_root=store_root
    )

    def read_svg() -> bytes:
        handle = store.open_exact(scope, ref, "svg")
        try:
            return handle.read(4096)
        finally:
            handle.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: read_svg(), range(8)))
    assert all(item == payloads["svg"] for item in results)


def test_generate_profile_env_and_portable_preflight(tmp_path, monkeypatch):
    env_map = generate_profile_env(
        "local_dev",
        artifact_root=tmp_path / "diagrams",
        cursor_secret="0" * 64,
    )
    assert env_map["DIAGRAM_RUNTIME_MODE"] == "portable"
    assert env_map["DIAGRAM_ENABLED"] == "true"
    assert env_map["DELIVERY_DISPATCH_ENABLED"] == "true"
    assert env_map["DELIVERY_POLICY_JSON"]

    prod_map = generate_profile_env("single_server_prod", cursor_secret="0" * 64)
    assert prod_map["DIAGRAM_RUNTIME_MODE"] == "hardened"
    assert prod_map["DIAGRAM_ENABLED"] == "false"
    assert prod_map["DIAGRAM_OPERATIONAL_APPROVAL"] == "false"
    assert prod_map["DELIVERY_DISPATCH_ENABLED"] == "false"
    assert prod_map["DELIVERY_OPERATIONAL_APPROVAL"] == "false"

    for key, val in env_map.items():
        monkeypatch.setenv(key, val)
    from backend.platform import config as cfg

    cfg.get_settings.cache_clear()
    try:
        report = preflight_inspect(mode="portable")
        assert report["ready"] is True, report
        assert report["mode"] == "portable"
    finally:
        cfg.get_settings.cache_clear()
