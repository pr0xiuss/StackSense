"""Deterministic prepared geometry and inert, font-independent SVG export."""

from __future__ import annotations

from collections.abc import Callable
from html import escape
from time import monotonic
from typing import Protocol

from backend.platform.delivery.contracts import DiagramTemplate, ExecutionControl
from backend.platform.diagrams.builders import BuiltDiagram, build_from_source
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.contracts import (
    Box,
    CanonicalDiagramScope,
    DiagramGroup,
    DiagramNode,
    DiagramSpec,
    DiagramViewRequest,
    Glyph,
    GlyphPlacement,
    LabelGeometry,
    LayoutProfile,
    LayoutSpec,
    Point,
    PreparedDiagram,
)
from backend.platform.diagrams.fonts import DiagramFonts, PreparedText
from backend.platform.diagrams.layout import (
    LayoutOutcome,
    LayoutScene,
    RuntimeEdge,
    RuntimeLabel,
    RuntimeNode,
)
from backend.platform.diagrams.model import canonical_bytes, digest, visual_id
from backend.platform.diagrams.query import DiagramSourceAdapter, SourceBudget
from backend.platform.diagrams.validation import DiagramValidator


class LayoutEngine(Protocol):
    def layout(
        self,
        spec_digest: str,
        profile: LayoutProfile,
        scene: LayoutScene,
        deadline: float,
        control: ExecutionControl,
    ) -> LayoutOutcome: ...


def reuse_geometry(
    base: PreparedDiagram, built: BuiltDiagram, limits: DiagramLimits
) -> LayoutSpec | None:
    """Reuse a true subset only; ambiguous parent/edge/label mappings need ELK."""
    spec = built.spec
    if spec == base.spec and built.presentation == base.layout.presentation:
        return base.layout
    if built.presentation != base.layout.presentation:
        return None
    if base.layout.ports:
        return None
    mapping: dict[str, str] = {}
    old_nodes = {n.entity.id: n for n in base.spec.nodes}
    for node in spec.nodes:
        old = old_nodes.get(node.entity.id)
        if old is None or (old.name, old.display_name, old.kind) != (
            node.name,
            node.display_name,
            node.kind,
        ):
            return None
        mapping[node.id] = old.id
    for group in spec.groups:
        candidates = [
            g
            for g in base.spec.groups
            if (g.kind, g.rule, g.container, g.label)
            == (group.kind, group.rule, group.container, group.label)
        ]
        if len(candidates) != 1:
            return None
        mapping[group.id] = candidates[0].id
    if len(set(mapping.values())) != len(mapping):
        return None
    old_sequence: tuple[DiagramNode | DiagramGroup, ...] = (
        *base.spec.nodes,
        *base.spec.groups,
    )
    new_sequence: tuple[DiagramNode | DiagramGroup, ...] = (*spec.nodes, *spec.groups)
    old_items = {n.id: n for n in old_sequence}
    for item in new_sequence:
        original = old_items[mapping[item.id]]
        parent = (
            item.parent_group_id if isinstance(item, DiagramGroup) else item.group_id
        )
        old_parent = (
            original.parent_group_id
            if isinstance(original, DiagramGroup)
            else original.group_id
        )
        if (mapping.get(parent) if parent else None) != old_parent:
            return None
    for edge in spec.edges:
        matching_edges = [
            e
            for e in base.spec.edges
            if e.members == edge.members
            and e.source_visual_id == mapping[edge.source_visual_id]
            and e.target_visual_id == mapping[edge.target_visual_id]
            and e.label == edge.label
        ]
        if len(matching_edges) != 1:
            return None
        mapping[edge.id] = matching_edges[0].id
    inverse = {old: new for new, old in mapping.items()}
    payload = base.layout.model_dump(mode="json", exclude={"layout_digest"})
    payload.update(diagram_id=spec.diagram_id, semantic_digest=spec.semantic_digest)
    for collection, key in (("nodes", "id"), ("groups", "id"), ("routes", "edge_id")):
        payload[collection] = [
            {**row, key: inverse[row[key]]}
            for row in payload[collection]
            if row[key] in inverse
        ]
    labels = []
    for row in payload["labels"]:
        old_owner = row["owner_id"]
        if old_owner not in inverse:
            continue
        role = next(
            (
                role
                for role in ("name", "kind", "relationship")
                if row["id"] == visual_id("label", (old_owner, role))
            ),
            None,
        )
        if role is None:
            return None
        owner = inverse[old_owner]
        labels.append(
            {**row, "id": visual_id("label", (owner, role)), "owner_id": owner}
        )
    payload["labels"] = labels
    if not spec.nodes and not spec.groups:
        payload.update(bounds=dict(x=0, y=0, width=0, height=0), glyphs=[], labels=[])
    payload["layout_digest"] = digest("ss.diagram.layout", payload)
    result = LayoutSpec.model_validate_json(canonical_bytes(payload))
    DiagramValidator(limits).layout(spec, result)
    return result


def prepare_diagram(
    source: DiagramSourceAdapter,
    scope: CanonicalDiagramScope,
    template: DiagramTemplate,
    layout_engine: LayoutEngine,
    profile: LayoutProfile,
    limits: DiagramLimits,
    deadline: float,
    control: ExecutionControl,
    request: DiagramViewRequest | None = None,
) -> tuple[BuiltDiagram, LayoutSpec]:
    """Authoritative shared pipeline for both preview and M1 diagram publication."""
    budget = SourceBudget(limits, deadline, control.checkpoint)
    built = build_from_source(source, scope, template, budget, request=request)
    control.checkpoint()
    fonts = DiagramFonts()
    try:
        layout = prepare_layout(
            built,
            fonts,
            layout_engine,
            profile,
            limits,
            deadline,
            control,
        )
    finally:
        fonts.close()
    return built, layout


def prepare_layout(
    built: BuiltDiagram,
    fonts: DiagramFonts,
    engine: LayoutEngine,
    profile: LayoutProfile,
    limits: DiagramLimits,
    deadline: float,
    control: ExecutionControl,
) -> LayoutSpec:
    """Labels are measured before ELK; placement uses its exact returned boxes."""
    spec = built.spec
    DiagramValidator(limits).semantic(spec, built.catalog)
    texts: dict[str, tuple[str, PreparedText]] = {}
    roles: dict[str, str] = {}
    nodes: list[RuntimeNode] = []
    items: tuple[DiagramGroup | DiagramNode, ...] = (*spec.groups, *spec.nodes)
    items_by_id = {item.id: item for item in items}
    for item in items:
        control.checkpoint()
        is_group = isinstance(item, DiagramGroup)
        is_presentation_card = is_group and (
            item.kind == "presentation_layer"
            or (
                isinstance(item, DiagramGroup)
                and item.rule == "presentation_unconnected_v1"
            )
        )
        text = fonts.prepare(
            (
                item.label
                if isinstance(item, DiagramGroup)
                else (item.display_name or item.name)
            ),
            bold=True,
            max_width=(
                132000 if is_presentation_card else 212000 if is_group else 132000
            ),
            font_size=(14000 if not is_group else None),
        )
        label_id = visual_id("label", (item.id, "name"))
        texts[label_id] = (item.id, text)
        roles[label_id] = "group" if is_group else "name"
        if isinstance(item, DiagramNode):
            kind_id = visual_id("label", (item.id, "kind"))
            texts[kind_id] = (
                item.id,
                fonts.prepare(item.kind.value, max_width=132000, font_size=11000),
            )
            roles[kind_id] = "kind"
        nodes.append(
            RuntimeNode(
                id=item.id,
                parent_id=(
                    item.parent_group_id
                    if isinstance(item, DiagramGroup)
                    else item.group_id
                ),
                width=190000,
                height=76000,
                ports=(),
            )
        )
    for edge in built.presentation.edges:
        edge_label = visual_id("label", (edge.id, "relationship"))
        texts[edge_label] = (
            edge.id,
            fonts.prepare(edge.label, bold=True, max_width=212000),
        )
        roles[edge_label] = "edge"
    scene = LayoutScene(
        nodes=tuple(sorted(nodes, key=lambda n: n.id)),
        edges=tuple(
            RuntimeEdge(id=e.id, source=e.source_visual_id, target=e.target_visual_id)
            for e in built.presentation.edges
        ),
        labels=tuple(
            RuntimeLabel(
                id=k,
                owner_id=owner,
                width=text.width,
                height=36000 if "\n" in text.display_text else 18000,
            )
            for k, (owner, text) in sorted(texts.items())
        ),
    )
    outcome = engine.layout(spec.semantic_digest, profile, scene, deadline, control)
    control.checkpoint()
    if monotonic() >= deadline:
        raise TimeoutError("diagram_timeout")
    glyphs: dict[str, Glyph] = {}
    labels: list[LabelGeometry] = []
    boxes = {p.id: p.box for p in (*outcome.geometry.nodes, *outcome.geometry.groups)}
    if set(texts) != {label.id for label in outcome.geometry.labels}:
        raise ValueError("diagram_integrity_error")
    for label in outcome.geometry.labels:
        owner, text = texts[label.id]
        if label.owner_id != owner:
            raise ValueError("diagram_integrity_error")
        box = label.box
        role = roles[label.id]
        if role != "edge":
            outer = boxes[owner]
            owner_item = items_by_id[owner]
            presentation_card = isinstance(owner_item, DiagramGroup) and (
                owner_item.kind == "presentation_layer"
                or owner_item.rule == "presentation_unconnected_v1"
            )
            name_label_id = visual_id("label", (owner, "name"))
            two_line_name = (
                isinstance(owner_item, DiagramNode)
                and "\n" in texts[name_label_id][1].display_text
            )
            box = Box(
                x=outer.x + (44000 if presentation_card or role != "group" else 24000),
                y=outer.y
                + (
                    12000
                    if role == "name"
                    else (
                        52000
                        if role == "kind" and two_line_name
                        else 39000 if role == "kind" else 8000
                    )
                ),
                width=text.width,
                height=36000 if "\n" in text.display_text else 18000,
            )
        glyphs.update((g.id, g) for g in text.glyphs)
        # Outlines use y-down coordinates and a baseline 14px below the box top.
        labels.append(
            LabelGeometry(
                id=label.id,
                owner_id=owner,
                box=box,
                display_text=text.display_text,
                original_text=text.original_text,
                glyphs=tuple(
                    GlyphPlacement(
                        glyph_id=p.glyph_id,
                        origin=Point(
                            x=box.x + p.origin.x,
                            y=box.y + 14000 + p.origin.y,
                        ),
                    )
                    for p in text.placements
                ),
                escaped=text.escaped,
                clipped=text.clipped,
            )
        )
    raw = dict(
        layout_schema_version="1.1.0",
        diagram_id=spec.diagram_id,
        semantic_digest=spec.semantic_digest,
        profile=outcome.profile,
        unit="milli_css_px",
        nodes=tuple(sorted(outcome.geometry.nodes, key=lambda item: item.id)),
        groups=tuple(sorted(outcome.geometry.groups, key=lambda item: item.id)),
        ports=tuple(sorted(outcome.geometry.ports, key=lambda item: item.id)),
        labels=tuple(sorted(labels, key=lambda label: label.id)),
        routes=tuple(sorted(outcome.geometry.routes, key=lambda item: item.edge_id)),
        glyphs=tuple(glyphs[k] for k in sorted(glyphs)),
        font_notice=fonts.notice,
        bounds=outcome.geometry.bounds,
        fallback=outcome.fallback,
        limitations=tuple(
            sorted(
                {
                    reason
                    for label in labels
                    for reason, applies in (
                        ("unsupported_text_escaped", label.escaped),
                        ("label_limitation", label.clipped),
                    )
                    if applies
                }
            )
        ),
        presentation=built.presentation,
    )
    result = LayoutSpec.model_validate_json(
        canonical_bytes({**raw, "layout_digest": digest("ss.diagram.layout", raw)})
    )
    DiagramValidator(limits).layout(spec, result)
    return result


def svg_bytes(
    spec: DiagramSpec,
    layout: LayoutSpec,
    limits: DiagramLimits,
    checkpoint: Callable[[], None] = lambda: None,
) -> bytes:
    """No user SVG/XML, external references, font lookup, CSS or executable tags."""
    DiagramValidator(limits).layout(spec, layout)
    chunks: list[bytes] = []
    size = 0

    def emit(value: str) -> None:
        nonlocal size
        checkpoint()
        data = value.encode("utf-8")
        size += len(data)
        if size > limits.max_svg_bytes:
            raise ValueError("diagram_limit_exceeded")
        chunks.append(data)

    b = layout.bounds
    emit(
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" '
        f'viewBox="{b.x} {b.y} {max(b.width, 1)} {max(b.height, 1)}">'
    )
    emit(f"<title>{escape(spec.template.value)}</title>")
    emit(f"<metadata>{escape(layout.font_notice)}</metadata>")
    spec_groups = {group.id: group for group in spec.groups}
    spec_nodes = {node.id: node for node in spec.nodes}
    overview_boundaries = {ref.id for ref in getattr(spec.view, "boundary_ids", ())}

    def visual_style(item_id: str) -> tuple[str, str, str | None]:
        group = spec_groups.get(item_id)
        node = spec_nodes.get(item_id)
        category: str | None = node.category if node is not None else None
        if group is not None:
            if group.container is not None and (
                group.container.id in overview_boundaries
                or (
                    spec.template.value == "system_overview"
                    and group.kind == "canonical_container"
                )
            ):
                category = "application"
            elif group.kind == "presentation_layer":
                role = group.label.split(" · ", 1)[0].lower()
                category = {
                    "services": "processing",
                    "workers": "processing",
                    "controllers": "application",
                    "endpoints": "interface",
                }.get(role)
            elif group.rule == "presentation_unconnected_v1":
                return "#262230", "#9ca3af", "6 4"
        return {
            "application": ("#29204d", "#9474e6", None),
            "processing": ("#083a43", "#14bec4", None),
            "persistence": ("#3c3018", "#d6a948", None),
            "external": ("#3c3018", "#d6a948", None),
            "interface": ("#102c43", "#38bdf8", None),
        }.get(category or "", ("#182330", "#39bdf8", None))

    def icon_category(item_id: str) -> str | None:
        item = spec_nodes.get(item_id)
        if item is not None:
            kind = item.kind.value
        else:
            group = spec_groups.get(item_id)
            if group is None or not (
                group.kind == "presentation_layer"
                or group.rule == "presentation_unconnected_v1"
            ):
                return None
            kind = group.label.split(" · ", 1)[0]
        value = kind.lower()
        if "application" in value:
            return "application"
        if "controller" in value or "endpoint" in value:
            return "interface"
        if any(token in value for token in ("database", "repository", "model")):
            return "persistence"
        if "worker" in value or "service" in value:
            return "processing"
        if any(token in value for token in ("broker", "queue", "topic")):
            return "messaging"
        return "generic"

    def icon_path(category: str) -> str:
        paths = {
            "application": "M 3 3 h 18 v 18 h -18 Z M 8 8 h 8 v 8 h -8 Z",
            "interface": (
                "M 4 4 h 6 v 6 h -6 Z M 14 4 h 6 v 6 h -6 Z "
                "M 4 14 h 6 v 6 h -6 Z M 14 14 h 6 v 6 h -6 Z"
            ),
            "persistence": (
                "M 3 6 C 3 2 21 2 21 6 v 12 C 21 22 3 22 3 18 Z "
                "M 3 6 C 3 10 21 10 21 6 M 3 12 C 3 16 21 16 21 12"
            ),
            "processing": ("M 12 2 L 22 12 L 12 22 L 2 12 Z"),
            "messaging": ("M 3 8 H 18 L 15 5 M 21 16 H 6 L 9 19"),
            "generic": ("M 12 2 L 22 12 L 12 22 L 2 12 Z M 9 9 h 6 v 6 h -6 Z"),
        }
        return paths[category]

    def group_depth(group_id: str) -> int:
        depth = 0
        parent = spec_groups[group_id].parent_group_id
        visited = {group_id}
        while parent is not None and parent in spec_groups and parent not in visited:
            visited.add(parent)
            depth += 1
            parent = spec_groups[parent].parent_group_id
        return depth

    ordered_groups = sorted(
        layout.groups, key=lambda item: (group_depth(item.id), item.id)
    )
    for item in (*ordered_groups, *layout.nodes):
        box: Box = item.box
        fill, stroke, dash = visual_style(item.id)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        emit(
            f'<rect x="{box.x}" y="{box.y}" width="{box.width}" '
            f'height="{box.height}" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="1000"{dash_attr}/>'
        )
        category = icon_category(item.id)
        if category is not None:
            x, y = box.x + 12000, box.y + (box.height - 24000) // 2
            emit(
                f'<path transform="translate({x} {y}) scale(1000)" '
                f'd="{icon_path(category)}" fill="none" '
                'stroke="#bcecff" stroke-width="1.7" stroke-linecap="round" '
                'stroke-linejoin="round"/>'
            )
    for route in layout.routes:
        for section in route.sections:
            points = (section.start, *section.bends, section.end)
            path = "M " + " L ".join(f"{p.x} {p.y}" for p in points)
            emit(f'<path d="{path}" fill="none" stroke="#39bdf8" stroke-width="1000"/>')
            # An inert arrowhead preserves static source-to-target direction.
            if len(points) >= 2:
                p, q = points[-2:]
                dx, dy = q.x - p.x, q.y - p.y
                scale = max(abs(dx), abs(dy), 1)
                ux, uy = dx * 6000 // scale, dy * 6000 // scale
                emit(
                    f'<path d="M {q.x - ux - uy // 2} {q.y - uy + ux // 2} '
                    f'L {q.x} {q.y} L {q.x - ux + uy // 2} {q.y - uy - ux // 2}" '
                    'fill="none" stroke="#39bdf8" stroke-width="1000"/>'
                )
    glyphs = {g.id: g for g in layout.glyphs}
    for label in layout.labels:
        # XML 1.0 disallows some canonical control characters even when escaped.
        original = "".join(
            (
                c
                if (
                    32 <= ord(c) <= 0xD7FF
                    or 0xE000 <= ord(c) <= 0xFFFD
                    or ord(c) >= 0x10000
                    or c in "\t\n\r"
                )
                else f"[U+{ord(c):04X}]"
            )
            for c in label.original_text
        )
        emit(f"<g><title>{escape(original)}</title>")
        for place in label.glyphs:
            commands = " ".join(
                c.command
                + (" " if c.operands else "")
                + " ".join(str(v) for v in c.operands)
                for c in glyphs[place.glyph_id].commands
            )
            emit(
                f'<path transform="translate({place.origin.x} {place.origin.y})" '
                f'd="{commands}" fill="#ecf5fc"/>'
            )
        emit("</g>")
    emit("</svg>")
    return b"".join(chunks)


def member_payloads(
    built: BuiltDiagram,
    layout: LayoutSpec,
    limits: DiagramLimits,
    checkpoint: Callable[[], None],
) -> dict[str, bytes]:
    DiagramValidator(limits).semantic(built.spec, built.catalog)
    result = {
        "spec": built.spec.to_bytes(),
        "layout": layout.to_bytes(),
        "members": built.catalog.to_bytes(),
        "svg": svg_bytes(built.spec, layout, limits, checkpoint),
    }
    for name, data in result.items():
        checkpoint()
        if len(data) > getattr(limits, f"max_{name}_bytes"):
            raise ValueError("diagram_limit_exceeded")
    if sum(map(len, result.values())) > limits.max_total_member_bytes:
        raise ValueError("diagram_limit_exceeded")
    return result
