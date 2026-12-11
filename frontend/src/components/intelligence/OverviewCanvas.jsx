import React, { useEffect, useMemo, useState } from 'react';
import { ReactFlow, ReactFlowProvider, Controls, MarkerType, BaseEdge, EdgeLabelRenderer, useNodesInitialized, useReactFlow } from '@xyflow/react';
import { buildGroupGraph, buildOverviewGraph, compoundOverviewGraph } from '../../services/overviewGraph.js';
import { overviewLayoutProfile } from '../../services/overviewLayoutProfiles.js';

function InitialFit() {
  const initialized = useNodesInitialized();
  const api = useReactFlow();
  useEffect(() => {
    if (!initialized) return undefined;
    // React Flow's measurements settle after node initialization; fitting too
    // early can leave the initial viewport at (0, 0) or clip the last layer.
    const frame = requestAnimationFrame(() => api.fitView({ padding: 0.1, maxZoom: 1 }));
    return () => cancelAnimationFrame(frame);
  }, [initialized, api]);
  return null;
}

function longestSegmentMidpoint(section) {
  if (!section) return null;
  const pts = [section.startPoint, ...(section.bendPoints || []), section.endPoint].filter(Boolean);
  if (pts.length < 2) return null;
  let bestMid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
  let bestLen = -1;
  for (let i = 0; i < pts.length - 1; i++) {
    const dx = pts[i + 1].x - pts[i].x;
    const dy = pts[i + 1].y - pts[i].y;
    const len = Math.hypot(dx, dy);
    if (len > bestLen) {
      bestLen = len;
      bestMid = { x: (pts[i].x + pts[i + 1].x) / 2, y: (pts[i].y + pts[i + 1].y) / 2 };
    }
  }
  return bestMid;
}

function OverviewEdge({ id, data, markerEnd, style }) {
  const sections = data.sections || [];
  const mid = longestSegmentMidpoint(sections[0]);
  const text = data.shortLabel || data.label;
  const count = data.members?.length || 0;
  return <>
    <g onClick={event => { event.stopPropagation(); data.onSelect?.(data); }} style={{ cursor: 'pointer' }}>{sections.map((section, index) => {
      const points = [section.startPoint, ...(section.bendPoints || []), section.endPoint];
      const path = points.map((point, position) => `${position ? 'L' : 'M'} ${point.x} ${point.y}`).join(' ');
      return <BaseEdge key={`${id}:${index}`} id={`${id}:${index}`} path={path} markerEnd={markerEnd} style={style} interactionWidth={18} />;
    })}</g>
    {mid && text && <EdgeLabelRenderer><button type="button" className="compact-overview-edge-pill nodrag nopan" style={{ transform: `translate(-50%, -50%) translate(${mid.x}px,${mid.y}px)` }} onClick={event => { event.stopPropagation(); data.onSelect?.(data); }} title={data.label}><span>{text}</span>{count > 1 && <span className="compact-overview-edge-count">{count}</span>}{data.mixedSupport && <span className="compact-overview-edge-mixed">mixed</span>}</button></EdgeLabelRenderer>}
  </>;
}
const edgeTypes = { overviewEdge: OverviewEdge };
const kindIcon = kind => {
  if (kind.includes('application')) return '▣';
  if (kind.includes('controller') || kind.includes('endpoint')) return '⌘';
  if (kind.includes('database') || kind.includes('repository') || kind.includes('model')) return '▤';
  if (kind.includes('worker') || kind.includes('service')) return '◇';
  if (kind.includes('broker') || kind.includes('queue') || kind.includes('topic')) return '⇄';
  return '◈';
};

// Unpublished, presentation-only overview: original records stay in spec and
// are available in the detailed view and relationship inspector.
export function OverviewCanvas({ spec, scope, expanded = false, isScopedView = false, onSelect, onSelectGroup, onSelectRelationship, onShowDetails }) {
  const graph = useMemo(() => {
    if (scope) return buildGroupGraph(spec, scope);
    const expandKinds = spec.template === 'component_architecture'
      ? (expanded ? ['controller', 'service', 'worker', 'repository', 'module'] : ['controller', 'service', 'worker', 'repository'])
      : (spec.template === 'dependency_map' ? ['controller'] : []);
    const base = buildOverviewGraph(spec, { includeDetails: expanded || spec.template !== 'system_overview', expandKinds, structuralGroups: spec.template === 'component_architecture', isScopedView });
    return ['system_overview', 'component_architecture', 'data_flow'].includes(spec.template) ? compoundOverviewGraph(base) : base;
  }, [spec, scope, expanded, isScopedView]);
  const [layout, setLayout] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    setLayout(null); setFailed(false);
    if (!graph.nodes.length) return () => { active = false; };
    let worker;
    try {
      worker = new Worker(new URL('../../workers/overviewLayout.worker.js', import.meta.url), { type: 'module' });
    } catch {
      setFailed(true);
      return () => { active = false; };
    }
    worker.onmessage = ({ data }) => { if (active) { if (data.error) setFailed(true); else setLayout({ graph, result: data.result }); } };
    worker.onerror = () => { if (active) setFailed(true); };
    const compound = scope?.compoundGroups || graph.compoundGroups || [];
    const grouped = new Set(compound.flatMap(group => group.memberIds));
    const leaf = node => ({ id: node.id, width: 190, height: 76 });
    worker.postMessage({ id: 'overview', layoutOptions: { ...overviewLayoutProfile(spec.template), 'elk.edgeLabels.placement': 'CENTER', ...(compound.length ? { 'elk.hierarchyHandling': 'INCLUDE_CHILDREN' } : {}) },
      children: [...graph.nodes.filter(node => !grouped.has(node.id)).map(leaf), ...compound.map(group => ({ id: `compound:${group.id}`, layoutOptions: { 'elk.padding': '[top=42,left=24,bottom=24,right=24]' }, children: graph.nodes.filter(node => group.memberIds.includes(node.id)).map(leaf) }))],
      edges: graph.edges.map(edge => ({ id: edge.id, sources: [edge.source_visual_id], targets: [edge.target_visual_id], ...(edge.label ? { labels: [{ text: edge.label, width: Math.max(76, Math.min(180, edge.label.length * 7 + 22)), height: 24 }] } : {}) }))
    });
    return () => { active = false; worker.terminate(); };
  }, [graph, spec.template, scope]);
  if (!graph.nodes.length) return <div role="status">No major elements are available in this summary. <button type="button" onClick={onShowDetails}>Open detailed view</button></div>;
  if (failed) return <div role="alert">The overview layout could not be generated. <button type="button" onClick={onShowDetails}>Open detailed view</button></div>;
  if (!layout || layout.graph !== graph) return <div role="status">Arranging the architecture overview…</div>;
  const boxes = new Map();
  const offsets = new Map([['overview', { x: 0, y: 0 }]]);
  const collect = (children, ox = 0, oy = 0) => children.forEach(node => {
    const box = { ...node, x: node.x + ox, y: node.y + oy };
    boxes.set(node.id, box); offsets.set(node.id, { x: box.x, y: box.y });
    if (node.children) collect(node.children, box.x, box.y);
  });
  collect(layout.result.children);
  const routes = new Map((layout.result.edges || []).map(edge => {
    const offset = offsets.get(edge.container) || { x: 0, y: 0 };
    const move = point => ({ x: point.x + offset.x, y: point.y + offset.y });
    return [edge.id, (edge.sections || []).map(section => ({ ...section, startPoint: move(section.startPoint), endPoint: move(section.endPoint), bendPoints: (section.bendPoints || []).map(move) }))];
  }));
  if (graph.nodes.some(node => !boxes.has(node.id)) || graph.edges.some(edge => !routes.get(edge.id)?.length)) return <div role="alert">The overview layout is incomplete. <button type="button" onClick={onShowDetails}>Open detailed view</button></div>;
  const compoundGroups = scope?.compoundGroups || graph.compoundGroups || [];
  const visualOwners = new Map(graph.nodes.map(node => [node.id, node.ownerId || (['application', 'frontend_application'].includes(node.kind) ? node.id : undefined)]));
  compoundGroups.forEach(group => visualOwners.set(`compound:${group.id}`, group.id));
  const hasCrossBoundary = graph.edges.some(edge => {
    const source = visualOwners.get(edge.source_visual_id), target = visualOwners.get(edge.target_visual_id);
    return source && target && source !== target;
  });
  const groupNodes = compoundGroups.filter(group => boxes.has(`compound:${group.id}`)).map(group => { const box = boxes.get(`compound:${group.id}`); return { id: `compound:${group.id}`, position: { x: box.x, y: box.y }, data: { label: group.label }, className: `compact-overview-container category-${group.category || 'default'}`, style: { width: box.width, height: box.height }, draggable: false, selectable: false, zIndex: -1 }; });
  const nodes = [...groupNodes, ...graph.nodes.map(node => ({ id: node.id, position: { x: boxes.get(node.id).x, y: boxes.get(node.id).y }, data: { label: <span className="compact-overview-label" title={node.members?.map(member => member.name).join(', ') || node.label}><span className="compact-overview-icon" aria-hidden="true">{kindIcon(node.kind)}</span><span><strong>{node.label}</strong><small>{node.boundary ? `${node.boundary} · ${node.members.length} members` : node.kind.replaceAll('_', ' ')}</small></span></span> }, className: `compact-overview-node category-${node.kind.replaceAll(/[^a-z_]/g, '-').replaceAll('_', '-')}`, draggable: false }))];
  const visualLabels = Object.fromEntries([...graph.nodes.map(node => [node.id, node.boundary ? `${node.label} (${node.boundary})` : node.label]), ...compoundGroups.map(group => [`compound:${group.id}`, group.label])]);
  const edges = graph.edges.map(edge => ({ id: edge.id, source: edge.source_visual_id, target: edge.target_visual_id, type: 'overviewEdge', markerEnd: { type: MarkerType.ArrowClosed, color: '#5dd5ff' }, style: { stroke: '#5dd5ff', strokeWidth: 2 }, data: { ...edge, visualLabels, sections: routes.get(edge.id) || [], onSelect: onSelectRelationship } }));
  return <><div className="ss-diagram-canvas compact-overview-canvas" aria-label="Architecture overview diagram"><ReactFlowProvider key={spec.diagram_id || spec.semantic_digest || 'overview'}><ReactFlow nodes={nodes} edges={edges} edgeTypes={edgeTypes} minZoom={0.1} maxZoom={2} nodesDraggable={false} nodesConnectable={false} onInit={instance => requestAnimationFrame(() => requestAnimationFrame(() => instance.fitView({ padding: 0.1, maxZoom: 1 })))} onNodeClick={(_, node) => { const item = graph.nodes.find(value => value.id === node.id); const boundary = compoundGroups.find(group => `compound:${group.id}` === node.id); if (item?.members) onSelectGroup(item); else if (item?.entity && spec.nodes.some(value => value.entity.id === item.entity.id)) onSelect(item.entity); else if (boundary?.entity && spec.nodes.some(value => value.entity.id === boundary.entity.id)) onSelect(boundary.entity); else if (item?.isBoundary || boundary?.entity) onShowDetails(); }} onEdgeClick={(_, edge) => onSelectRelationship(edge.data)}><InitialFit /><Controls showInteractive={false} /></ReactFlow></ReactFlowProvider></div>{isScopedView && graph.nodes.length === 1 && graph.edges.length === 0 && <p className="diagram-workspace-coverage" role="status">No recorded relationships were found for this entity in the selected architecture version.</p>}<p className="diagram-workspace-coverage">{graph.nodes.length + (scope ? 0 : compoundGroups.length)} {scope ? 'group members' : 'summary elements'} · {graph.edges.length} grouped connections. {scope ? 'Only relationships between these members are shown.' : 'Groups use recorded entity kinds and application boundaries; responsibility is not inferred.'} {graph.hiddenMembers} relationship records from the loaded diagram are not shown here. {scope ? 'Return to the system summary to explore another group.' : 'Select a group to inspect its members, or open the detailed view for the original elements and relationships.'}</p>{!scope && compoundGroups.length > 1 && !hasCrossBoundary && <p className="diagram-workspace-coverage">No cross-application connection is shown in this partial view. This does not establish that the applications do not communicate.</p>}</>;
}
