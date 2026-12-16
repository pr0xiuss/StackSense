"""Regression tests for balanced Data Flow hub layout and Dependency Map spreading."""

from __future__ import annotations

import time

import pytest

from backend.platform.delivery.contracts import ExecutionControl
from backend.platform.diagrams.configuration import DiagramLimits
from backend.platform.diagrams.layout import (
    TEMPLATE_LAYOUT_PROFILES,
    LayoutScene,
    RuntimeEdge,
    RuntimeLabel,
    RuntimeNode,
    create_layout_profile,
)
from backend.platform.diagrams.local_layout import (
    LocalLayoutEngine,
    _font_manifest_digest,
    _local_runtime_lock,
)
from backend.platform.diagrams.model import DiagramTemplate


class _Control(ExecutionControl):
    def checkpoint(self) -> None:
        return None


def _hex_id(prefix: str, idx: int) -> str:
    return f"{prefix}:{idx:064x}"


@pytest.mark.parametrize("spoke_count", [4, 12, 20])
def test_data_flow_hub_distributes_spokes_deterministically(spoke_count: int) -> None:
    limits = DiagramLimits()
    engine = LocalLayoutEngine(limits)
    profile = create_layout_profile(
        TEMPLATE_LAYOUT_PROFILES[DiagramTemplate.DATA_FLOW],
        _local_runtime_lock(),
        _font_manifest_digest(),
    )

    hub_id = _hex_id("dn", 0)
    nodes = [
        RuntimeNode(id=hub_id, parent_id=None, width=190000, height=76000, ports=())
    ]
    edges = []
    labels = [
        RuntimeLabel(id=_hex_id("dl", 0), owner_id=hub_id, width=100000, height=18000)
    ]
    for i in range(1, spoke_count + 1):
        sid = _hex_id("dn", i)
        eid = _hex_id("de", i)
        lid = _hex_id("dl", i * 2)
        nlid = _hex_id("dl", i * 2 + 1)
        nodes.append(
            RuntimeNode(id=sid, parent_id=None, width=190000, height=76000, ports=())
        )
        edges.append(RuntimeEdge(id=eid, source=sid, target=hub_id))
        labels.append(RuntimeLabel(id=nlid, owner_id=sid, width=90000, height=18000))
        labels.append(RuntimeLabel(id=lid, owner_id=eid, width=60000, height=18000))

    scene = LayoutScene(
        nodes=tuple(sorted(nodes, key=lambda n: n.id)),
        edges=tuple(sorted(edges, key=lambda e: e.id)),
        labels=tuple(sorted(labels, key=lambda lbl: lbl.id)),
    )
    digest = "a" * 64
    out1 = engine.layout(digest, profile, scene, time.monotonic() + 30, _Control())
    out2 = engine.layout(digest, profile, scene, time.monotonic() + 30, _Control())
    assert out1.geometry == out2.geometry

    boxes = {n.id: n.box for n in out1.geometry.nodes}
    hub = boxes[hub_id]
    hcx = hub.x + hub.width / 2
    hcy = hub.y + hub.height / 2

    if spoke_count >= 12:
        # Must use all 4 sides rather than stacking every node on the left
        spoke_boxes = [b for nid, b in boxes.items() if nid != hub_id]
        top_y = min(b.y for b in spoke_boxes)
        bot_y = max(b.y for b in spoke_boxes)
        middle_boxes = [b for b in spoke_boxes if top_y < b.y < bot_y]
        left_x = min(b.x for b in middle_boxes)
        right_x = max(b.x for b in middle_boxes)
        left = sum(1 for b in middle_boxes if b.x == left_x)
        right = sum(1 for b in middle_boxes if b.x == right_x)
        top = sum(1 for b in spoke_boxes if b.y == top_y)
        bottom = sum(1 for b in spoke_boxes if b.y == bot_y)
        assert (left, right, top, bottom) == (
            spoke_count // 4,
            spoke_count // 4,
            spoke_count // 4,
            spoke_count // 4,
        )

    # Verify zero pairwise node box overlaps
    all_boxes = list(boxes.values())
    for i in range(len(all_boxes)):
        for j in range(i + 1, len(all_boxes)):
            a, b = all_boxes[i], all_boxes[j]
            overlap_x = a.x < b.x + b.width and b.x < a.x + a.width
            overlap_y = a.y < b.y + b.height and b.y < a.y + a.height
            assert not (overlap_x and overlap_y)
    assert len(out1.geometry.routes) == spoke_count
    assert hcx > 0 and hcy > 0


def test_dependency_map_separates_dense_nodes_and_parallel_edges() -> None:
    limits = DiagramLimits()
    engine = LocalLayoutEngine(limits)
    profile = create_layout_profile(
        TEMPLATE_LAYOUT_PROFILES[DiagramTemplate.DEPENDENCY],
        _local_runtime_lock(),
        _font_manifest_digest(),
    )

    nodes = [
        RuntimeNode(
            id=_hex_id("dn", i), parent_id=None, width=190000, height=76000, ports=()
        )
        for i in range(10)
    ]
    edges = []
    labels = [
        RuntimeLabel(
            id=_hex_id("dl", i), owner_id=_hex_id("dn", i), width=90000, height=18000
        )
        for i in range(10)
    ]
    eid_idx = 100
    for i in range(1, 10):
        for _ in range(2 if i <= 2 else 1):
            eid = _hex_id("de", eid_idx)
            lid = _hex_id("dl", eid_idx)
            eid_idx += 1
            edges.append(
                RuntimeEdge(id=eid, source=_hex_id("dn", i), target=_hex_id("dn", 0))
            )
            labels.append(RuntimeLabel(id=lid, owner_id=eid, width=60000, height=18000))

    scene = LayoutScene(
        nodes=tuple(sorted(nodes, key=lambda n: n.id)),
        edges=tuple(sorted(edges, key=lambda e: e.id)),
        labels=tuple(sorted(labels, key=lambda lbl: lbl.id)),
    )
    out = engine.layout("b" * 64, profile, scene, time.monotonic() + 30, _Control())
    boxes = [n.box for n in out.geometry.nodes]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            overlap_x = a.x < b.x + b.width + 50000 and b.x < a.x + a.width + 50000
            overlap_y = a.y < b.y + b.height + 50000 and b.y < a.y + a.height + 50000
            assert not (overlap_x and overlap_y)
    assert len(out.geometry.routes) == len(edges)
