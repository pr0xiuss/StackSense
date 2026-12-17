// Installation-owned, one-shot protocol endpoint. Never a user-script runner.
import ELK from 'elkjs/lib/elk.bundled.js';

const MAX_INPUT = 16 * 1024 * 1024;
const MAX_OUTPUT = 32 * 1024 * 1024;
const id = /^(diagram:\/\/|d[ngepl]:|dpe:|gl:)[0-9a-f]{64}$/;
const hash = /^[0-9a-f]{64}$/;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const profiles = new Set(['architecture_compound_v1', 'dependency_layered_v1', 'static_flow_v1', 'system_overview_v2', 'component_architecture_v2', 'dependency_map_v2', 'data_flow_v2', 'simple_layered_v1']);
const cmp = (a,b) => a < b ? -1 : a > b ? 1 : 0;
function exact(o, keys) {
  if (!o || typeof o !== 'object' || Array.isArray(o) ||
      Object.keys(o).sort().join('|') !== [...keys].sort().join('|')) throw Error('invalid_input');
}
function integer(v, max = 1000000000) {
  if (!Number.isSafeInteger(v) || v < 0 || v > max || Object.is(v, -0)) throw Error('invalid_input');
}
function canonical(v) {
  if (typeof v === 'string') return JSON.stringify(v).replace(/[\u0000-\u001f]/g, c => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`)
    .replace(/\\([bfnrt])/g, (_, c) => ({b:'\\u0008',f:'\\u000c',n:'\\u000a',r:'\\u000d',t:'\\u0009'}[c]));
  if (v === null || typeof v === 'boolean') return JSON.stringify(v);
  if (typeof v === 'number') { integer(v); return String(v); }
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`;
  return `{${Object.keys(v).sort().map(k => `${canonical(k)}:${canonical(v[k])}`).join(',')}}`;
}
async function readRequest() {
  const parts = []; let length = 0;
  for await (const part of process.stdin) {
    length += part.length;
    if (length > MAX_INPUT + 4) throw Error('capacity');
    parts.push(part);
  }
  const bytes = Buffer.concat(parts);
  if (bytes.length < 4 || bytes.readUInt32BE(0) !== bytes.length - 4) throw Error('invalid_input');
  const body = new TextDecoder('utf-8', {fatal:true}).decode(bytes.subarray(4));
  const r = JSON.parse(body);
  if (canonical(r) !== body) throw Error('invalid_input'); // rejects duplicate wire keys
  exact(r, ['protocol_version','request_id','semantic_digest','profile','nodes','edges','labels']);
  if (r.protocol_version !== 1 || !uuid.test(r.request_id) || !hash.test(r.semantic_digest)) throw Error('invalid_input');
  exact(r.profile, ['id','version','engine','engine_version','runtime_version','font_profile','fingerprint']);
  if (!profiles.has(r.profile.id) || r.profile.version !== '1.0.0' || r.profile.engine !== 'elkjs' ||
      r.profile.engine_version !== '0.12.1' || r.profile.runtime_version !== '24.22.3' ||
      r.profile.font_profile !== 'dejavu_paths_2_37_v1' || !hash.test(r.profile.fingerprint)) throw Error('invalid_input');
  for (const [name,max] of [['nodes',1256],['edges',4000],['labels',100000]]) {
    if (!Array.isArray(r[name]) || r[name].length > max) throw Error('capacity');
  }
  const ids = new Set(), ports = new Set();
  for (const n of r.nodes) {
    exact(n, ['id','parent_id','width','height','ports']);
    if (!id.test(n.id) || !(n.id.startsWith('dn:')||n.id.startsWith('dg:')) || ids.has(n.id) || !Array.isArray(n.ports)) throw Error('invalid_input');
    ids.add(n.id); integer(n.width); integer(n.height);
    if (!n.width || !n.height) throw Error('invalid_input');
    for (const p of n.ports) {
      exact(p, ['id','side','order']); integer(p.order);
      if (!id.test(p.id) || !p.id.startsWith('dp:') || ports.has(p.id) || !['NORTH','SOUTH','EAST','WEST'].includes(p.side)) throw Error('invalid_input');
      ports.add(p.id);
    }
  }
  const byId = new Map(r.nodes.map(n=>[n.id,n]));
  for (const n of r.nodes) {
    const chain = new Set([n.id]); let parent = n.parent_id;
    while (parent !== null) {
      if (!ids.has(parent) || chain.has(parent)) throw Error('invalid_input');
      chain.add(parent); parent = byId.get(parent).parent_id;
    }
  }
  const edgeIds = new Set();
  for (const e of r.edges) {
    exact(e, ['id','source','target']);
    if (!id.test(e.id) || !(e.id.startsWith('de:') || e.id.startsWith('dpe:')) || edgeIds.has(e.id) || !ids.has(e.source) || !ids.has(e.target)) throw Error('invalid_input');
    edgeIds.add(e.id);
  }
  const labelIds = new Set();
  for (const l of r.labels) {
    exact(l, ['id','owner_id','width','height']); integer(l.width); integer(l.height);
    if (!id.test(l.id) || !l.id.startsWith('dl:') || labelIds.has(l.id) || !(ids.has(l.owner_id) || edgeIds.has(l.owner_id))) throw Error('invalid_input');
    labelIds.add(l.id);
  }
  return r;
}
function write(response) {
  const body = Buffer.from(JSON.stringify(response));
  if (body.length > MAX_OUTPUT) throw Error('capacity');
  const prefix = Buffer.alloc(4); prefix.writeUInt32BE(body.length);
  process.stdout.write(prefix); process.stdout.write(body);
}
function separateStressNetwork(layout, padding = 64) {
  const nodes = (layout.children || []).map(node => ({ ...node }));
  // Gentle deterministic de-crowding pass for dense central clusters
  for (let pass = 0; pass < 50; pass += 1) {
    let moved = false;
    for (let i = 0; i < nodes.length; i += 1) for (let j = i + 1; j < nodes.length; j += 1) {
      const a = nodes[i], b = nodes[j];
      const ax = a.x + a.width / 2, ay = a.y + a.height / 2;
      const bx = b.x + b.width / 2, by = b.y + b.height / 2;
      let dx = bx - ax, dy = by - ay;
      if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) { dx = cmp(a.id, b.id) || 1; dy = 0.5; }
      const dist = Math.hypot(dx, dy);
      const minCenter = Math.max(285, (a.width + b.width) / 2 + padding, (a.height + b.height) / 2 + padding);
      if (dist >= minCenter) continue;
      const push = (minCenter - dist) * 0.28;
      const ux = dx / dist, uy = dy / dist;
      a.x -= ux * push; a.y -= uy * push;
      b.x += ux * push; b.y += uy * push;
      moved = true;
    }
    if (!moved) break;
  }
  let changed = true;
  for (let pass = 0; pass < 220; pass += 1) {
    let collisions = 0;
    for (let i = 0; i < nodes.length; i += 1) for (let j = i + 1; j < nodes.length; j += 1) {
      const a = nodes[i], b = nodes[j];
      const dx = (b.x + b.width / 2) - (a.x + a.width / 2);
      const dy = (b.y + b.height / 2) - (a.y + a.height / 2);
      const px = (a.width + b.width) / 2 + padding - Math.abs(dx);
      const py = (a.height + b.height) / 2 + padding - Math.abs(dy);
      if (px <= 0 || py <= 0) continue;
      collisions += 1; changed = true;
      if (px < py) { const step = (px + 0.2) / 2 * (dx < 0 ? -1 : 1); a.x -= step; b.x += step; }
      else { const step = (py + 0.2) / 2 * (dy < 0 ? -1 : 1); a.y -= step; b.y += step; }
    }
    if (!collisions) break;
  }
  const ordered = [...nodes].sort((a,b) => a.x-b.x || a.y-b.y || cmp(a.id,b.id));
  for (let i = 0; i < ordered.length; i += 1) {
    const node = ordered[i];
    for (let j = 0; j < i; j += 1) {
      const earlier = ordered[j];
      const verticalOverlap = node.y < earlier.y + earlier.height + padding && earlier.y < node.y + node.height + padding;
      if (verticalOverlap && node.x < earlier.x + earlier.width + padding && earlier.x < node.x + node.width + padding) {
        node.x = earlier.x + earlier.width + padding; changed = true; j = -1;
      }
    }
  }
  if (!changed) return layout;
  const byId = new Map(nodes.map(node => [node.id, node]));
  const boundary = (from, to, perpOffset = 0) => {
    const cx = from.x + from.width / 2, cy = from.y + from.height / 2;
    const tx = to.x + to.width / 2, ty = to.y + to.height / 2;
    const dx = tx - cx, dy = ty - cy;
    const dist = Math.max(Math.hypot(dx, dy), 0.001);
    const nx = -dy / dist, ny = dx / dist;
    const scale = 1 / Math.max(Math.abs(dx) / (from.width / 2), Math.abs(dy) / (from.height / 2), 0.00001);
    const bx = Math.max(from.x, Math.min(from.x + from.width, cx + dx * scale + nx * perpOffset));
    const by = Math.max(from.y, Math.min(from.y + from.height, cy + dy * scale + ny * perpOffset));
    return { x: bx, y: by };
  };
  const pairGroups = new Map();
  for (const edge of (layout.edges || [])) {
    const s = edge.sources?.[0], t = edge.targets?.[0];
    if (!s || !t) continue;
    const key = cmp(s, t) <= 0 ? `${s}|${t}` : `${t}|${s}`;
    if (!pairGroups.has(key)) pairGroups.set(key, []);
    pairGroups.get(key).push(edge);
  }
  for (const grp of pairGroups.values()) grp.sort((a, b) => cmp(a.id, b.id));
  const segIntersectsBox = (p1, p2, box) => {
    const minX = Math.min(p1.x, p2.x), maxX = Math.max(p1.x, p2.x);
    const minY = Math.min(p1.y, p2.y), maxY = Math.max(p1.y, p2.y);
    if (maxX < box.x || minX > box.x + box.width || maxY < box.y || minY > box.y + box.height) return false;
    for (let t = 0.15; t <= 0.85; t += 0.14) {
      const px = p1.x + (p2.x - p1.x) * t, py = p1.y + (p2.y - p1.y) * t;
      if (px >= box.x - 4 && px <= box.x + box.width + 4 && py >= box.y - 4 && py <= box.y + box.height + 4) return true;
    }
    return false;
  };
  const edges = (layout.edges || []).map(edge => {
    const source = byId.get(edge.sources?.[0]), target = byId.get(edge.targets?.[0]);
    if (!source || !target || source === target) return edge;
    const s = edge.sources[0], t = edge.targets[0];
    const key = cmp(s, t) <= 0 ? `${s}|${t}` : `${t}|${s}`;
    const grp = pairGroups.get(key) || [edge];
    const idx = grp.indexOf(edge);
    const signedOffset = (idx - (grp.length - 1) / 2) * 24;
    const startPoint = boundary(source, target, signedOffset * 0.45);
    const endPoint = boundary(target, source, -signedOffset * 0.45);
    const dx = endPoint.x - startPoint.x, dy = endPoint.y - startPoint.y;
    const dist = Math.max(Math.hypot(dx, dy), 0.001);
    const nx = -dy / dist, ny = dx / dist;
    let bendOffset = signedOffset;
    if (grp.length === 1 && dist > 120) {
      const hitsNode = nodes.some(n => n.id !== source.id && n.id !== target.id && segIntersectsBox(startPoint, endPoint, n));
      if (hitsNode) bendOffset = ((edge.id.charCodeAt(3) % 2 === 0) ? 1 : -1) * 42;
    }
    const midX = (startPoint.x + endPoint.x) / 2 + nx * bendOffset;
    const midY = (startPoint.y + endPoint.y) / 2 + ny * bendOffset;
    const bends = Math.abs(bendOffset) > 1 ? [{ x: midX, y: midY }] : [];
    const labels = (edge.labels || []).map(l => ({
      ...l,
      x: midX - (l.width || 0) / 2,
      y: midY - (l.height || 0) / 2,
    }));
    return { ...edge, container: layout.id, labels, sections: [{ id: `${edge.id}:spaced`, startPoint, bendPoints: bends, endPoint }] };
  });
  return { ...layout, children: nodes, edges };
}

async function layoutDataFlowComponent(r, members, roots, options, rawChildrenMap) {
  const memberEdges = [...r.edges].filter(e => members.has(e.source) && members.has(e.target)).sort((a, b) => cmp(a.id, b.id));
  const nodeMap = new Map(r.nodes.filter(n => members.has(n.id)).map(n => [n.id, n]));
  const incident = new Map([...members].map(id => [id, []]));
  for (const e of memberEdges) {
    incident.get(e.source).push({ edge: e, other: e.target, dir: 'out' });
    incident.get(e.target).push({ edge: e, other: e.source, dir: 'in' });
  }
  const isFlatLeaf = id => {
    const n = nodeMap.get(id);
    return n && n.parent_id === null && (rawChildrenMap.get(id) || []).length === 0;
  };
  const pureSpokesOf = new Map();
  const claimedSpoke = new Set();
  const hubCandidates = [...members]
    .filter(id => isFlatLeaf(id) && incident.get(id).length >= 8)
    .sort((a, b) => incident.get(b).length - incident.get(a).length || cmp(a, b));

  for (const hubId of hubCandidates) {
    if (claimedSpoke.has(hubId)) continue;
    const spokes = [];
    const seen = new Set();
    for (const item of incident.get(hubId)) {
      const sId = item.other;
      if (sId === hubId || seen.has(sId) || claimedSpoke.has(sId) || !isFlatLeaf(sId)) continue;
      const sEdges = incident.get(sId);
      if (sEdges.every(se => se.other === hubId)) {
        seen.add(sId);
        spokes.push({ id: sId, dir: item.dir, edgeIds: sEdges.map(se => se.edge.id) });
      }
    }
    if (spokes.length >= 8) {
      spokes.sort((a, b) => cmp(a.dir, b.dir) || cmp(a.edgeIds[0], b.edgeIds[0]) || cmp(a.id, b.id));
      pureSpokesOf.set(hubId, spokes);
      for (const s of spokes) claimedSpoke.add(s.id);
    }
  }

  if (pureSpokesOf.size === 0) {
    const graph = {
      id: 'root', layoutOptions: options,
      children: roots.filter(n => members.has(n.id)),
      edges: memberEdges.map(e => ({
        id: e.id, sources: [e.source], targets: [e.target],
        labels: r.labels.filter(l => l.owner_id === e.id).map(l => ({
          id: l.id, text: l.id, width: l.width / 1000, height: l.height / 1000,
          layoutOptions: { 'org.eclipse.elk.edgeLabels.placement': 'CENTER' },
        })),
      })),
    };
    return await new ELK().layout(graph);
  }

  const coreRoots = roots.filter(n => members.has(n.id) && !claimedSpoke.has(n.id));
  const coreEdges = memberEdges.filter(e => !claimedSpoke.has(e.source) && !claimedSpoke.has(e.target));
  const coreGraph = {
    id: 'root', layoutOptions: options,
    children: coreRoots,
    edges: coreEdges.map(e => ({
      id: e.id, sources: [e.source], targets: [e.target],
      labels: r.labels.filter(l => l.owner_id === e.id).map(l => ({
        id: l.id, text: l.id, width: l.width / 1000, height: l.height / 1000,
        layoutOptions: { 'org.eclipse.elk.edgeLabels.placement': 'CENTER' },
      })),
    })),
  };
  const output = await new ELK().layout(coreGraph);
  const coreNodes = (output.children || []).map(n => ({ ...n }));
  const coreById = new Map(coreNodes.map(n => [n.id, n]));

  // Compute envelope needed around each hub so multiple hubs never collide
  const spokeW = 190, spokeH = 76, gapX = 36, gapY = 34, hubPadX = 185, hubPadY = 135;
  const hubEnvelopes = new Map();
  for (const [hubId, spokes] of pureSpokesOf.entries()) {
    const n = spokes.length;
    const perSide = [Math.ceil(n / 4), Math.ceil((n - Math.ceil(n / 4)) / 3), Math.ceil((n - Math.ceil(n / 4) - Math.ceil((n - Math.ceil(n / 4)) / 3)) / 2)];
    perSide.push(n - perSide[0] - perSide[1] - perSide[2]);
    const [nL, nR, nT, nB] = perSide;
    const leftCols = Math.max(1, Math.ceil(nL / 6));
    const rightCols = Math.max(1, Math.ceil(nR / 6));
    const topRows = Math.max(1, Math.ceil(nT / 6));
    const botRows = Math.max(1, Math.ceil(nB / 6));
    const colHalfH = Math.max(
      hubPadY,
      (Math.min(6, Math.max(nL, nR)) * spokeH + Math.max(0, Math.min(6, Math.max(nL, nR)) - 1) * gapY) / 2 + gapY
    );
    hubEnvelopes.set(hubId, {
      left: nL ? hubPadX + leftCols * spokeW + (leftCols - 1) * gapX : 0,
      right: nR ? hubPadX + rightCols * spokeW + (rightCols - 1) * gapX : 0,
      top: nT ? colHalfH + topRows * spokeH + (topRows - 1) * gapY : 0,
      bottom: nB ? colHalfH + botRows * spokeH + (botRows - 1) * gapY : 0,
      colHalfH,
      counts: perSide,
    });
  }

  // Separate core hubs/nodes if their spoke envelopes overlap
  const origCorePos = new Map(coreNodes.map(n => [n.id, { x: n.x, y: n.y }]));
  for (let pass = 0; pass < 30; pass += 1) {
    let shifted = false;
    for (let i = 0; i < coreNodes.length; i += 1) for (let j = i + 1; j < coreNodes.length; j += 1) {
      const a = coreNodes[i], b = coreNodes[j];
      const ea = hubEnvelopes.get(a.id) || { left: 24, right: 24, top: 24, bottom: 24 };
      const eb = hubEnvelopes.get(b.id) || { left: 24, right: 24, top: 24, bottom: 24 };
      const ax0 = a.x - ea.left, ax1 = a.x + a.width + ea.right, ay0 = a.y - ea.top, ay1 = a.y + a.height + ea.bottom;
      const bx0 = b.x - eb.left, bx1 = b.x + b.width + eb.right, by0 = b.y - eb.top, by1 = b.y + b.height + eb.bottom;
      const ox = Math.min(ax1, bx1) - Math.max(ax0, bx0) + 40;
      const oy = Math.min(ay1, by1) - Math.max(ay0, by0) + 40;
      if (ox > 0 && oy > 0) {
        shifted = true;
        if (ox < oy) {
          const step = ox / 2;
          if ((a.x + a.width / 2) <= (b.x + b.width / 2)) { a.x -= step; b.x += step; } else { a.x += step; b.x -= step; }
        } else {
          const step = oy / 2;
          if ((a.y + a.height / 2) <= (b.y + b.height / 2)) { a.y -= step; b.y += step; } else { a.y += step; b.y -= step; }
        }
      }
    }
    if (!shifted) break;
  }

  const placedNodes = [...coreNodes];
  const addedEdges = [];
  const rootById = new Map(roots.map(rn => [rn.id, rn]));

  // Keep ELK-routed core edges attached to shifted core nodes
  const updatedCoreEdges = (output.edges || []).map(edge => {
    const sId = edge.sources?.[0], tId = edge.targets?.[0];
    const sOrig = origCorePos.get(sId), tOrig = origCorePos.get(tId);
    const sCur = coreById.get(sId), tCur = coreById.get(tId);
    if (!sOrig || !tOrig || !sCur || !tCur) return edge;
    const dSx = sCur.x - sOrig.x, dSy = sCur.y - sOrig.y;
    const dTx = tCur.x - tOrig.x, dTy = tCur.y - tOrig.y;
    if (dSx === 0 && dSy === 0 && dTx === 0 && dTy === 0) return edge;
    const sections = (edge.sections || []).map(sec => {
      const startPoint = { x: sec.startPoint.x + dSx, y: sec.startPoint.y + dSy };
      const endPoint = { x: sec.endPoint.x + dTx, y: sec.endPoint.y + dTy };
      let bendPoints;
      if (dSx === dTx && dSy === dTy) {
        bendPoints = (sec.bendPoints || []).map(p => ({ x: p.x + dSx, y: p.y + dSy }));
      } else {
        const midX = (startPoint.x + endPoint.x) / 2;
        bendPoints = [{ x: midX, y: startPoint.y }, { x: midX, y: endPoint.y }];
      }
      return { ...sec, startPoint, bendPoints, endPoint };
    });
    const labels = (edge.labels || []).map(l => ({
      ...l,
      x: (l.x || 0) + (dSx + dTx) / 2,
      y: (l.y || 0) + (dSy + dTy) / 2,
    }));
    return { ...edge, sections, labels };
  });

  for (const [hubId, spokes] of pureSpokesOf.entries()) {
    const hub = coreById.get(hubId);
    const env = hubEnvelopes.get(hubId);
    const [nL, nR, nT, nB] = env.counts;
    const sides = [
      { name: 'LEFT', items: spokes.slice(0, nL) },
      { name: 'RIGHT', items: spokes.slice(nL, nL + nR) },
      { name: 'TOP', items: spokes.slice(nL + nR, nL + nR + nT) },
      { name: 'BOTTOM', items: spokes.slice(nL + nR + nT) },
    ];
    const hx = hub.x, hy = hub.y, hw = hub.width, hh = hub.height;
    const hcx = hx + hw / 2, hcy = hy + hh / 2;

    for (const side of sides) {
      const items = side.items;
      if (!items.length) continue;
      const cap = 6;
      const bands = Math.ceil(items.length / cap);
      for (let i = 0; i < items.length; i += 1) {
        const sp = items[i];
        const sRoot = rootById.get(sp.id);
        const sw = sRoot.width, sh = sRoot.height;
        const band = Math.floor(i / cap);
        const inBandIdx = i % cap;
        const inBandCount = Math.min(cap, items.length - band * cap);
        let sx = hx, sy = hy;
        if (side.name === 'LEFT' || side.name === 'RIGHT') {
          const totalH = inBandCount * sh + (inBandCount - 1) * gapY;
          const startY = hcy - totalH / 2;
          sy = startY + inBandIdx * (sh + gapY);
          sx = side.name === 'LEFT'
            ? hx - hubPadX - sw - band * (sw + gapX)
            : hx + hw + hubPadX + band * (sw + gapX);
        } else {
          const totalW = inBandCount * sw + (inBandCount - 1) * gapX;
          const startX = hcx - totalW / 2;
          sx = startX + inBandIdx * (sw + gapX);
          const clearTop = Math.min(hy - hubPadY, hcy - env.colHalfH);
          const clearBot = Math.max(hy + hh + hubPadY, hcy + env.colHalfH);
          sy = side.name === 'TOP'
            ? clearTop - sh - band * (sh + gapY)
            : clearBot + band * (sh + gapY);
        }
        placedNodes.push({ ...sRoot, x: sx, y: sy });

        // Route all edges between this spoke and hub
        const spokeEdges = memberEdges.filter(e => (e.source === sp.id && e.target === hubId) || (e.source === hubId && e.target === sp.id));
        spokeEdges.forEach((edge, eIdx) => {
          const sToH = edge.source === sp.id;
          const laneShift = (eIdx - (spokeEdges.length - 1) / 2) * 14;
          const frac = (i + 1) / (items.length + 1);
          let spPt, hubPt, bends, lblX, lblY;
          const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
          if (side.name === 'LEFT' || side.name === 'RIGHT') {
            const onLeft = side.name === 'LEFT';
            spPt = { x: onLeft ? sx + sw : sx, y: clamp(sy + sh / 2 + laneShift, sy + 4, sy + sh - 4) };
            hubPt = { x: onLeft ? hx : hx + hw, y: clamp(hy + hh * frac + laneShift * 0.4, hy + 4, hy + hh - 4) };
            const channelRatio = 0.25 + 0.55 * ((i + 0.5) / items.length);
            const midX = onLeft
              ? sx + sw + (hx - (sx + sw)) * channelRatio
              : hx + hw + (sx - (hx + hw)) * (1 - channelRatio);
            bends = [{ x: midX, y: spPt.y }, { x: midX, y: hubPt.y }];
            lblX = (spPt.x + midX) / 2;
            lblY = spPt.y - 12;
          } else {
            const onTop = side.name === 'TOP';
            spPt = { x: clamp(sx + sw / 2 + laneShift, sx + 4, sx + sw - 4), y: onTop ? sy + sh : sy };
            hubPt = { x: clamp(hx + hw * frac + laneShift * 0.4, hx + 4, hx + hw - 4), y: onTop ? hy : hy + hh };
            const channelRatio = 0.25 + 0.55 * ((i + 0.5) / items.length);
            const midY = onTop
              ? sy + sh + (hy - (sy + sh)) * channelRatio
              : hy + hh + (sy - (hy + hh)) * (1 - channelRatio);
            bends = [{ x: spPt.x, y: midY }, { x: hubPt.x, y: midY }];
            lblX = spPt.x;
            lblY = (spPt.y + midY) / 2;
          }
          const startPoint = sToH ? spPt : hubPt;
          const endPoint = sToH ? hubPt : spPt;
          const orderedBends = sToH ? bends : [...bends].reverse();
          const eLabels = r.labels.filter(l => l.owner_id === edge.id).map(l => ({
            id: l.id, text: l.id, width: l.width / 1000, height: l.height / 1000,
            x: lblX - (l.width / 1000) / 2,
            y: lblY - (l.height / 1000) / 2,
          }));
          addedEdges.push({
            id: edge.id, sources: [edge.source], targets: [edge.target],
            container: 'root', labels: eLabels,
            sections: [{ id: `${edge.id}:hub`, startPoint, bendPoints: orderedBends, endPoint }],
          });
        });
      }
    }
  }

  return {
    ...output,
    children: placedNodes,
    edges: [...updatedCoreEdges, ...addedEdges],
  };
}
async function layout(r) {
  const simple = r.profile.id === 'simple_layered_v1';
  const template = {
    system_overview_v2: {algorithm:'layered',direction:'DOWN',nodeSpacing:'56',layerSpacing:'72',placement:'NETWORK_SIMPLEX'},
    component_architecture_v2: {algorithm:'layered',direction:'DOWN',nodeSpacing:'64',layerSpacing:'86',placement:'BRANDES_KOEPF'},
    dependency_map_v2: {algorithm:'stress',direction:null,nodeSpacing:'90',layerSpacing:'300',placement:null},
    data_flow_v2: {algorithm:'layered',direction:'RIGHT',nodeSpacing:'70',layerSpacing:'135',placement:'NETWORK_SIMPLEX'},
  }[r.profile.id] || {algorithm:'layered',direction:'DOWN',nodeSpacing:'40',layerSpacing:'60',placement:'NETWORK_SIMPLEX'};
  const options = {
    'elk.algorithm':template.algorithm, ...(template.direction ? {'elk.direction':template.direction} : {}), 'elk.randomSeed':'42',
    'elk.edgeRouting': simple ? 'POLYLINE':'ORTHOGONAL',
    'elk.hierarchyHandling':'INCLUDE_CHILDREN', 'elk.spacing.nodeNode':template.nodeSpacing,
    'elk.layered.spacing.nodeNodeBetweenLayers':template.layerSpacing,
    ...(template.placement ? {'elk.layered.nodePlacement.strategy':template.placement} : {}),
    ...(template.algorithm === 'stress' ? {'elk.stress.desiredEdgeLength':template.layerSpacing} : {}),
    'elk.padding':'[top=48,left=24,bottom=24,right=24]',
    // Edges are declared at root even when ELK assigns a nested container.
    // Normalize their routes/labels to root coordinates before shelf packing.
    'elk.json.edgeCoords':'ROOT',
  };
  const children = new Map(r.nodes.map(n=>[n.id, []]));
  const roots = [];
  for (const n of [...r.nodes].sort((a,b)=>cmp(a.id,b.id))) {
    const node = {id:n.id,width:n.width/1000,height:n.height/1000,children:children.get(n.id),layoutOptions:options,
      ports:simple ? [] : [...n.ports].sort((a,b)=>a.order-b.order || cmp(a.id,b.id)).map(p=>({id:p.id,width:0,height:0,layoutOptions:{'elk.port.side':p.side,'elk.port.index':String(p.order)}})),
      labels:r.labels.filter(l=>l.owner_id===n.id).map(l=>({id:l.id,width:l.width/1000,height:l.height/1000}))};
    if (n.parent_id === null || simple) roots.push(node); else children.get(n.parent_id).push(node);
  }
  const parent = new Map(r.nodes.map(n=>[n.id,n.id]));
  function find(x) { while(parent.get(x)!==x) { parent.set(x,parent.get(parent.get(x))); x=parent.get(x); } return x; }
  function union(a,b) { const x=find(a),y=find(b); if(x!==y) parent.set(cmp(x,y)<0?y:x,cmp(x,y)<0?x:y); }
  for(const n of r.nodes) if(n.parent_id!==null) union(n.id,n.parent_id);
  for(const e of r.edges) union(e.source,e.target);
  const components = new Map();
  for(const n of r.nodes) { const key=find(n.id); if(!components.has(key)) components.set(key,new Set()); components.get(key).add(n.id); }
  const geometry = {nodes:[],groups:[],ports:[],labels:[],routes:[],bounds:{x:0,y:0,width:0,height:0}};
  const groupIds = new Set(r.nodes.filter(n=>n.id.startsWith('dg:')).map(n=>n.id));
  function visit(n, dx, dy) {
    const x=dx+(n.x||0), y=dy+(n.y||0);
    if (n.id !== 'root') (groupIds.has(n.id)?geometry.groups:geometry.nodes).push({id:n.id,box:{x,y,width:n.width,height:n.height}});
    for (const p of n.ports||[]) geometry.ports.push({id:p.id,owner_id:n.id,point:{x:x+p.x,y:y+p.y}});
    for (const l of n.labels||[]) geometry.labels.push({id:l.id,owner_id:n.id,box:{x:x+(l.x||0),y:y+(l.y||0),width:l.width,height:l.height}});
    for (const e of n.edges||[]) {
      geometry.routes.push({edge_id:e.id,sections:(e.sections||[]).map(s=>({start:{x:x+s.startPoint.x,y:y+s.startPoint.y},bends:(s.bendPoints||[]).map(p=>({x:x+p.x,y:y+p.y})),end:{x:x+s.endPoint.x,y:y+s.endPoint.y}}))});
      for (const l of e.labels||[]) geometry.labels.push({id:l.id,owner_id:e.id,box:{x:x+(l.x||0),y:y+(l.y||0),width:l.width,height:l.height}});
    }
    for (const child of n.children||[]) visit(child,x,y);
  }
  const parts=[];
  for(const [key, members] of [...components.entries()].sort((a,b)=>cmp(a[0],b[0]))) {
    let output;
    if (r.profile.id === 'data_flow_v2') {
      output = await layoutDataFlowComponent(r, members, roots, options, children);
    } else {
      const graph = {id:'root',layoutOptions:options,children:roots.filter(n=>members.has(n.id)),
        edges:[...r.edges].filter(e=>members.has(e.source)).sort((a,b)=>cmp(a.id,b.id)).map(e=>({id:e.id,sources:[e.source],targets:[e.target],
          // ELK ignores empty-text labels even with measured dimensions. Pass
          // only their opaque IDs (never source text) and label-scoped placement
          // so the engine reserves space instead of stacking them at (0,0).
          labels:r.labels.filter(l=>l.owner_id===e.id).map(l=>({id:l.id,text:l.id,width:l.width/1000,height:l.height/1000,
            layoutOptions:{'org.eclipse.elk.edgeLabels.placement':'CENTER'}}))}))};
      output=await new ELK().layout(graph);
    }
    if(!Number.isFinite(output.width)||!Number.isFinite(output.height)||output.width>1000000||output.height>1000000) throw Error('capacity');
    if(template.algorithm==='stress') output=separateStressNetwork(output);
    const allPts = [];
    for (const n of (output.children || [])) allPts.push({ x: n.x || 0, y: n.y || 0 }, { x: (n.x || 0) + n.width, y: (n.y || 0) + n.height });
    if (r.profile.id === 'data_flow_v2' || r.profile.id === 'dependency_map_v2') {
      for (const e of (output.edges || [])) {
        for (const s of (e.sections || [])) allPts.push(s.startPoint, ...(s.bendPoints || []), s.endPoint);
        for (const l of (e.labels || [])) allPts.push({ x: l.x || 0, y: l.y || 0 }, { x: (l.x || 0) + (l.width || 0), y: (l.y || 0) + (l.height || 0) });
      }
    }
    const minX=Math.min(0,...allPts.map(p=>p.x));
    const minY=Math.min(0,...allPts.map(p=>p.y));
    const maxX=Math.max(output.width,...allPts.map(p=>p.x));
    const maxY=Math.max(output.height,...allPts.map(p=>p.y));
    const width=maxX-minX,height=maxY-minY;
    if(!Number.isFinite(width)||!Number.isFinite(height)||width>1000000||height>1000000) throw Error('capacity');
    parts.push({key,output,offsetX:-minX,offsetY:-minY,width,height});
  }
  const gap=48;
  const area=parts.reduce((sum,part)=>sum+(part.width+gap)*(part.height+gap),0);
  const rowWidth=Math.max(Math.sqrt(area*1.5),...parts.map(part=>part.width));
  let x=gap,y=gap,rowHeight=0;
  for(const part of parts) {
    if(x>gap && x+part.width>rowWidth+gap) { x=gap; y+=rowHeight+gap; rowHeight=0; }
    visit(part.output,x+part.offsetX,y+part.offsetY);
    geometry.bounds.width=Math.max(geometry.bounds.width,x+part.width);
    geometry.bounds.height=Math.max(geometry.bounds.height,y+part.height);
    x+=part.width+gap; rowHeight=Math.max(rowHeight,part.height);
  }
  if(simple && geometry.groups.length) {
    const boxes=new Map([...geometry.nodes,...geometry.groups].map(n=>[n.id,n.box]));
    const input=new Map(r.nodes.map(n=>[n.id,n]));
    const complete=new Set();
    function enclose(id) {
      if(complete.has(id)) return boxes.get(id);
      const children=r.nodes.filter(n=>n.parent_id===id).map(n=>groupIds.has(n.id)?enclose(n.id):boxes.get(n.id));
      if(children.length) {
        const left=Math.min(...children.map(b=>b.x))-24;
        const top=Math.min(...children.map(b=>b.y))-48;
        boxes.set(id,{x:left,y:top,width:Math.max(...children.map(b=>b.x+b.width))-left+24,
          height:Math.max(...children.map(b=>b.y+b.height))-top+24});
      }
      complete.add(id); return boxes.get(id);
    }
    for(const group of geometry.groups) group.box=enclose(group.id);
    for(const label of geometry.labels) if(groupIds.has(label.owner_id)) {
      const box=boxes.get(label.owner_id); label.box.x=box.x+24; label.box.y=box.y+12;
    }
    const edges=new Map(r.edges.map(e=>[e.id,e]));
    for(const route of geometry.routes) {
      const edge=edges.get(route.edge_id);
      if(!groupIds.has(edge.source)&&!groupIds.has(edge.target)) continue;
      const a=boxes.get(edge.source),b=boxes.get(edge.target);
      const start={x:a.x+a.width/2,y:a.y+a.height},end={x:b.x+b.width/2,y:b.y};
      const middle=(start.y+end.y)/2;
      route.sections=[{start,bends:[{x:start.x,y:middle},{x:end.x,y:middle}],end}];
      for(const label of geometry.labels) if(label.owner_id===edge.id) {
        label.box.x=(start.x+end.x-label.box.width)/2; label.box.y=middle;
      }
    }
    const points=[];
    const boxPoints=b=>points.push({x:b.x,y:b.y},{x:b.x+b.width,y:b.y+b.height});
    for(const n of [...geometry.nodes,...geometry.groups,...geometry.labels]) boxPoints(n.box);
    for(const route of geometry.routes) for(const s of route.sections) points.push(s.start,...s.bends,s.end);
    let left=0,top=0,right=0,bottom=0;
    for(const p of points) { left=Math.min(left,p.x);top=Math.min(top,p.y);right=Math.max(right,p.x);bottom=Math.max(bottom,p.y); }
    for(const n of [...geometry.nodes,...geometry.groups,...geometry.labels]) { n.box.x-=left; n.box.y-=top; }
    for(const route of geometry.routes) for(const s of route.sections) for(const p of [s.start,...s.bends,s.end]) { p.x-=left;p.y-=top; }
    geometry.bounds={x:0,y:0,width:right-left,height:bottom-top};
  }
  return geometry;
}
let request;
try {
  // Local preview accepts the installed Node; it is never a published artifact.
  request = await readRequest();
  const geometry = await layout(request);
  write({protocol_version:1,request_id:request.request_id,semantic_digest:request.semantic_digest,
    profile_fingerprint:request.profile.fingerprint,geometry});
} catch (error) {
  if (request) write({protocol_version:1,request_id:request.request_id,error:['invalid_input','capacity'].includes(error.message)?error.message:'layout_failed'});
  process.exitCode=1;
}
