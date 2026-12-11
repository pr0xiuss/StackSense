// Separate only overlapping rectangles, then route each existing relationship
// between its real endpoints. No nodes or relationships are synthesized.
export function separateNetwork(layout, padding = 18) {
  const nodes = (layout.children || []).map(node => ({ ...node }));
  let changed = false;
  for (let pass = 0; pass < 180; pass += 1) {
    let collisions = 0;
    for (let i = 0; i < nodes.length; i += 1) for (let j = i + 1; j < nodes.length; j += 1) {
      const a = nodes[i], b = nodes[j];
      const dx = (b.x + b.width / 2) - (a.x + a.width / 2);
      const dy = (b.y + b.height / 2) - (a.y + a.height / 2);
      const px = (a.width + b.width) / 2 + padding - Math.abs(dx);
      const py = (a.height + b.height) / 2 + padding - Math.abs(dy);
      if (px <= 0 || py <= 0) continue;
      collisions += 1; changed = true;
      if (px < py) { const step = (px + 0.1) / 2 * (dx < 0 ? -1 : 1); a.x -= step; b.x += step; }
      else { const step = (py + 0.1) / 2 * (dy < 0 ? -1 : 1); a.y -= step; b.y += step; }
    }
    if (!collisions) break;
  }
  // Dense or coincident layouts can still overlap after iterative relaxation.
  // A deterministic sweep guarantees separation without dropping any nodes.
  const ordered = [...nodes].sort((a, b) => a.x - b.x || a.y - b.y || a.id.localeCompare(b.id));
  for (let i = 0; i < ordered.length; i += 1) {
    const node = ordered[i];
    for (let j = 0; j < i; j += 1) {
      const earlier = ordered[j];
      const verticalOverlap = node.y < earlier.y + earlier.height + padding && earlier.y < node.y + node.height + padding;
      if (verticalOverlap && node.x < earlier.x + earlier.width + padding && earlier.x < node.x + node.width + padding) {
        node.x = earlier.x + earlier.width + padding;
        changed = true;
        j = -1;
      }
    }
  }
  if (!changed) return layout;
  const byId = new Map(nodes.map(node => [node.id, node]));
  const boundary = (from, to) => {
    const x = from.x + from.width / 2, y = from.y + from.height / 2;
    const dx = to.x + to.width / 2 - x, dy = to.y + to.height / 2 - y;
    const scale = 1 / Math.max(Math.abs(dx) / (from.width / 2), Math.abs(dy) / (from.height / 2), 0.00001);
    return { x: x + dx * scale, y: y + dy * scale };
  };
  const edges = (layout.edges || []).map(edge => {
    const source = byId.get(edge.sources?.[0]), target = byId.get(edge.targets?.[0]);
    if (!source || !target || source === target) return edge;
    return { ...edge, container: layout.id, sections: [{ id: `${edge.id}:spaced`, startPoint: boundary(source, target), endPoint: boundary(target, source) }] };
  });
  return { ...layout, children: nodes, edges };
}
