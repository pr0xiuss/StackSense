"""Development-only, unpublished ELK layout; never registered as a sealed artifact.

Unlike the production runner this executes Node as the current user without a
filesystem or network sandbox. Only use with trusted local repositories.
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import tempfile
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from time import monotonic
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from backend.platform.analysis.architecture.dto import ArchitectureVersionResponse
from backend.platform.delivery.contracts import DiagramTemplate, ExecutionControl
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.contracts import (
    DiagramSpec,
    DiagramViewRequest,
    LayoutProfile,
    LayoutSpec,
)
from backend.platform.diagrams.layout import (
    LayoutGeometryFailure,
    LayoutOutcome,
    LayoutRequest,
    LayoutScene,
    LockedFile,
    RuntimeAssetLock,
    RuntimeGeometry,
    create_layout_profile,
    parse_geometry,
)

if TYPE_CHECKING:
    from backend.platform.diagrams.builders import BuiltDiagram

# Local process-only cache. Access is checked by the API before every lookup;
# entries are never accepted generations and disappear on process restart.
_CACHE: OrderedDict[
    tuple[str, str, str, str, str], tuple[DiagramSpec, LayoutSpec, bytes, int]
] = OrderedDict()
_CACHE_LOCK = Lock()
_CACHE_MAX_BYTES = 32 * 1024 * 1024


def _overview_request(
    limits: DiagramLimits, selected_entity_ids: tuple[UUID, ...] = ()
) -> DiagramViewRequest:
    return DiagramViewRequest(
        root_ids=(),
        entity_kinds=(),
        statuses=(),
        relationship_kinds=(),
        include_contains=False,
        depth=min(1, limits.max_depth),
        direction="outgoing",
        collapsed_group_ids=(),
        selected_entity_ids=selected_entity_ids,
    )


def _select_overview_ids(
    candidates: list[tuple[str, UUID]], limit: int
) -> tuple[UUID, ...]:
    """Deterministically share the existing C2 selection budget across kinds."""
    buckets: dict[str, deque[UUID]] = {}
    for kind, entity_id in sorted(candidates, key=lambda item: (item[0], str(item[1]))):
        buckets.setdefault(kind, deque()).append(entity_id)
    selected: list[UUID] = []
    while len(selected) < limit and buckets:
        for kind in tuple(buckets):
            selected.append(buckets[kind].popleft())
            if not buckets[kind]:
                del buckets[kind]
            if len(selected) == limit:
                break
    return tuple(sorted(selected, key=str))


def _build_local_model(
    record: ArchitectureVersionResponse,
    template: DiagramTemplate,
    database_url: str,
    limits: DiagramLimits,
    deadline: float,
    checkpoint: Callable[[], None],
    view: DiagramViewRequest | None = None,
) -> BuiltDiagram:
    """Build the existing bounded C2 model without invoking a layout engine."""
    from backend.platform.diagrams.builders import build_from_source
    from backend.platform.diagrams.model import template_rules
    from backend.platform.diagrams.query import (
        SourceBudget,
        SourceEntity,
        canonical_read_source,
    )
    from backend.platform.diagrams.service import canonical_scope

    budget = SourceBudget(limits, deadline, checkpoint)
    request = view
    with canonical_read_source(database_url, budget) as source:
        if template == DiagramTemplate.OVERVIEW and request is None:
            scope = canonical_scope(record)
            kinds = set(template_rules(template).default_kinds)
            candidates = []
            for item in source.scan("entities", scope, budget):
                if isinstance(item, SourceEntity) and item.kind in kinds:
                    candidates.append((item.kind.value, item.record.id))
            request = _overview_request(
                limits, _select_overview_ids(candidates, limits.max_selected_ids)
            )
        return build_from_source(
            source, canonical_scope(record), template, budget, request=request
        )


def build_local_spec(
    record: ArchitectureVersionResponse,
    template: DiagramTemplate,
    database_url: str,
    view: DiagramViewRequest | None = None,
) -> DiagramSpec:
    """Return the exact-version local model without performing ELK layout."""
    limits = DiagramLimits()
    deadline = monotonic() + limits.build_seconds

    def checkpoint() -> None:
        if monotonic() >= deadline:
            raise TimeoutError("diagram_timeout")

    return _build_local_model(
        record, template, database_url, limits, deadline, checkpoint, view
    ).spec


def render_local_diagram(
    record: ArchitectureVersionResponse, template: DiagramTemplate, database_url: str
) -> tuple[DiagramSpec, LayoutSpec, bytes]:
    """Build transient spec, layout and SVG from the exact published version."""
    from backend.platform.diagrams.export import prepare_layout, svg_bytes
    from backend.platform.diagrams.fonts import DiagramFonts
    from backend.platform.diagrams.layout import LockedFile, create_layout_profile

    class Control:
        def checkpoint(self) -> None:
            if monotonic() >= deadline:
                raise TimeoutError("diagram_timeout")

        def should_stop(self) -> bool:
            return monotonic() >= deadline

    key = (
        hashlib.sha256(database_url.encode()).hexdigest(),
        str(record.project_id),
        str(record.id),
        record.content_digest,
        template.value,
    )
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached[0], cached[1], cached[2]
    limits = DiagramLimits()
    deadline = monotonic() + limits.build_seconds
    control = Control()
    built = _build_local_model(
        record, template, database_url, limits, deadline, control.checkpoint
    )
    root = Path(__file__).parent / "layout_runtime"
    node = shutil.which("node")
    if node is None:
        raise ValueError("diagram_runtime_unavailable")
    paths = {
        "node": Path(node),
        "helper": root / "local_elk_layout.mjs",
        "elk": root / "node_modules/elkjs/lib/elk.bundled.js",
    }
    lock = SimpleNamespace(
        files=tuple(
            LockedFile(path=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            for name, path in sorted(paths.items())
        )
    )
    profile_name = {
        "system_overview": "system_overview_v2",
        "component_architecture": "component_architecture_v2",
        "dependency_map": "dependency_map_v2",
        "data_flow": "data_flow_v2",
    }[template.value]
    fonts = DiagramFonts()
    try:
        profile = create_layout_profile(profile_name, lock, fonts.manifest_digest())
        layout = prepare_layout(
            built,
            fonts,
            LocalLayoutEngine(limits, overview=template == DiagramTemplate.OVERVIEW),
            profile,
            limits,
            deadline,
            control,
        )
        svg = svg_bytes(built.spec, layout, limits, control.checkpoint)
        size = len(built.spec.to_bytes()) + len(layout.to_bytes()) + len(svg)
        if size <= _CACHE_MAX_BYTES:
            with _CACHE_LOCK:
                _CACHE[key] = (built.spec, layout, svg, size)
                _CACHE.move_to_end(key)
                while sum(item[3] for item in _CACHE.values()) > _CACHE_MAX_BYTES:
                    _CACHE.popitem(last=False)
        return built.spec, layout, svg
    finally:
        fonts.close()


def render_local_svg(
    record: ArchitectureVersionResponse, template: DiagramTemplate, database_url: str
) -> bytes:
    """Return the SVG portion of a local, unpublished diagram."""
    return render_local_diagram(record, template, database_url)[2]


class LocalLayoutEngine:
    """Run the existing bounded protocol without claiming production isolation."""

    def __init__(self, limits: DiagramLimits, *, overview: bool = False) -> None:
        self.limits = limits
        self.overview = overview

    def layout(
        self,
        spec_digest: str,
        profile: LayoutProfile,
        scene: LayoutScene,
        deadline: float,
        control: ExecutionControl,
    ) -> LayoutOutcome:
        control.checkpoint()
        node = shutil.which("node")
        helper = Path(__file__).parent / "layout_runtime" / "local_elk_layout.mjs"
        if node is None or not helper.is_file():
            raise ValueError("diagram_runtime_unavailable")
        request = LayoutRequest(
            protocol_version=1,
            request_id=uuid4(),
            semantic_digest=spec_digest,
            profile=profile,
            **scene.model_dump(),
        )
        payload = request.to_bytes()
        if len(payload) > self.limits.max_helper_input_bytes:
            raise ValueError("diagram_limit_exceeded")
        timeout = min(self.limits.helper_wall_seconds, deadline - monotonic())
        if timeout <= 0:
            raise TimeoutError("diagram_timeout")
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                result = subprocess.run(
                    [node, str(helper), *(["--overview"] if self.overview else [])],
                    input=struct.pack("!I", len(payload)) + payload,
                    stdout=output,
                    stderr=errors,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError("diagram_timeout") from exc
            control.checkpoint()
            if result.returncode != 0:
                raise ValueError("diagram_runtime_unavailable")
            output.seek(0)
            data = output.read(self.limits.max_helper_output_bytes + 5)
        try:
            return LayoutOutcome(
                parse_geometry(data, request, self.limits), profile, "none"
            )
        except LayoutGeometryFailure:
            control.checkpoint()
            if profile.id == "simple_layered_v1" or monotonic() >= deadline:
                raise
            fallback = create_layout_profile(
                "simple_layered_v1",
                _local_runtime_lock(),
                _font_manifest_digest(),
            )
            fallback_geometry = self._layout_once(
                spec_digest, fallback, scene, deadline, control
            )
            return LayoutOutcome(fallback_geometry, fallback, "simple_layered")

    def _layout_once(
        self,
        spec_digest: str,
        profile: LayoutProfile,
        scene: LayoutScene,
        deadline: float,
        control: ExecutionControl,
    ) -> RuntimeGeometry:
        control.checkpoint()
        node = shutil.which("node")
        helper = Path(__file__).parent / "layout_runtime" / "local_elk_layout.mjs"
        if node is None or not helper.is_file():
            raise ValueError("diagram_runtime_unavailable")
        request = LayoutRequest(
            protocol_version=1,
            request_id=uuid4(),
            semantic_digest=spec_digest,
            profile=profile,
            **scene.model_dump(),
        )
        payload = request.to_bytes()
        if len(payload) > self.limits.max_helper_input_bytes:
            raise ValueError("diagram_limit_exceeded")
        timeout = min(self.limits.helper_wall_seconds, deadline - monotonic())
        if timeout <= 0:
            raise TimeoutError("diagram_timeout")
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                result = subprocess.run(
                    [node, str(helper)],
                    input=struct.pack("!I", len(payload)) + payload,
                    stdout=output,
                    stderr=errors,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError("diagram_timeout") from exc
            control.checkpoint()
            if result.returncode != 0:
                raise ValueError("diagram_runtime_unavailable")
            output.seek(0)
            data = output.read(self.limits.max_helper_output_bytes + 5)
        return parse_geometry(data, request, self.limits)


def _local_runtime_lock() -> RuntimeAssetLock:
    runtime_dir = Path(__file__).parent / "layout_runtime"
    helper = runtime_dir / "local_elk_layout.mjs"
    candidates = (
        runtime_dir / "node_modules" / "elkjs" / "lib" / "elk.bundled.js",
        Path(__file__).resolve().parents[3]
        / "frontend"
        / "node_modules"
        / "elkjs"
        / "lib"
        / "elk.bundled.js",
    )
    elk = next((path for path in candidates if path.is_file()), None)
    if not helper.is_file() or elk is None:
        raise ValueError("diagram_runtime_unavailable")
    return SimpleNamespace(
        files=tuple(
            LockedFile(
                path=path, sha256=hashlib.sha256(source.read_bytes()).hexdigest()
            )
            for path, source in (
                ("layout_runtime/local_elk_layout.mjs", helper),
                ("elkjs/lib/elk.bundled.js", elk),
            )
        )
    )


def _font_manifest_digest() -> str:
    from backend.platform.diagrams.fonts import DiagramFonts

    fonts = DiagramFonts()
    try:
        return fonts.manifest_digest()
    finally:
        fonts.close()
