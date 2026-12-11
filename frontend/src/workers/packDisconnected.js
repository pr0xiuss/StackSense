// Pack independently connected ELK components without changing their internal
// geometry or synthesizing edges. Compound members move with their parent.
export function packDisconnected(graph, gap = 48) {
  const children = graph.children || [];
  if (children.length < 2) return graph;
  const rootOf = new Map();
  const register = (node, root) => {
    rootOf.set(node.id, root);
    (node.children || []).forEach(child => register(child, root));
  };
  children.forEach(node => register(node, node.id));
  if (children.some(node => ![node.x, node.y, node.width, node.height].every(Number.isFinite))) return graph;
  const parent = new Map(children.map(node => [node.id, node.id]));
  const find = id => {
    while (parent.get(id) !== id) id = parent.get(id);
    return id;
  };
  for (const edge of graph.edges || []) {
    const endpoints = [...(edge.sources || []), ...(edge.targets || [])];
    if (endpoints.length < 2 || endpoints.some(id => !rootOf.has(id))) return graph;
    const ids = endpoints.map(id => rootOf.get(id));
    if (ids.length < 2) continue;
    const first = find(ids[0]);
    ids.slice(1).forEach(id => { parent.set(find(id), first); });
  }
  const components = new Map();
  children.forEach(node => {
    const root = find(node.id);
    if (!components.has(root)) components.set(root, { nodes: [], edges: [], minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity });
    components.get(root).nodes.push(node);
  });
  if (components.size < 2) return graph;
  const include = (part, x, y) => {
    part.minX = Math.min(part.minX, x); part.minY = Math.min(part.minY, y);
    part.maxX = Math.max(part.maxX, x); part.maxY = Math.max(part.maxY, y);
  };
  for (const part of components.values()) for (const node of part.nodes) {
    include(part, node.x, node.y); include(part, node.x + node.width, node.y + node.height);
  }
  for (const edge of graph.edges || []) {
    const root = rootOf.get((edge.sources || [])[0]);
    if (!root) continue;
    const part = components.get(find(root));
    // ELK nested edge coordinates are relative to their container and move
    // with it. Root-level routes instead need the same translation as nodes.
    if (edge.container && edge.container !== graph.id) continue;
    part.edges.push(edge);
    for (const section of edge.sections || []) for (const point of [section.startPoint, ...(section.bendPoints || []), section.endPoint]) {
      if (point) include(part, point.x, point.y);
    }
  }
  const parts = [...components.values()].sort((a, b) => a.minY - b.minY || a.minX - b.minX || a.nodes[0].id.localeCompare(b.nodes[0].id));
  const area = parts.reduce((sum, part) => sum + (part.maxX - part.minX + gap) * (part.maxY - part.minY + gap), 0);
  const rowWidth = Math.max(Math.sqrt(area * 1.5), ...parts.map(part => part.maxX - part.minX));
  let x = gap, y = gap, rowHeight = 0;
  for (const part of parts) {
    const width = part.maxX - part.minX, height = part.maxY - part.minY;
    if (x > gap && x + width > rowWidth + gap) { x = gap; y += rowHeight + gap; rowHeight = 0; }
    const dx = x - part.minX, dy = y - part.minY;
    part.nodes.forEach(node => { node.x += dx; node.y += dy; });
    for (const edge of part.edges) for (const section of edge.sections || []) for (const point of [section.startPoint, ...(section.bendPoints || []), section.endPoint]) {
      if (point) { point.x += dx; point.y += dy; }
    }
    x += width + gap; rowHeight = Math.max(rowHeight, height);
  }
  graph.width = rowWidth + 2 * gap; graph.height = y + rowHeight + gap;
  return graph;
}
