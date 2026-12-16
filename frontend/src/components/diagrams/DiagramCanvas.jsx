import React, { memo, useEffect, useMemo, useRef, useState } from 'react';
import { ReactFlow, ReactFlowProvider, Controls, Handle, Position, useReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { toReactFlow } from '../../services/diagramAdapter.js';
import { diagramIconPath } from '../../services/diagramIcon.js';
import { computeOneHopNeighborhood } from '../../services/diagramNeighborhood.js';

function Labels({ labels, glyphs, origin = { x: 0, y: 0 } }) {
  return labels.map(label => <g key={label.id}><title>{label.original_text}</title>{label.glyphs.map((place, i) => {
    const glyph = glyphs.get(place.glyph_id);
    const d = glyph.commands.map(command => command.command + ' ' + command.operands.join(' ')).join(' ');
    return <path key={i} d={d} transform={`translate(${place.origin.x - origin.x} ${place.origin.y - origin.y})`} fill="currentColor" />;
  })}</g>);
}
export const DiagramNode = memo(function DiagramNode({ data, selected }) {
  const item = data.item;
  const label = item.display_name || item.name;
  return <div className={`ss-diagram-node nodrag nopan ${selected ? 'is-selected' : ''}`} data-category={item.category} style={{ width: data.box.width / 1000, height: data.box.height / 1000, cursor: 'pointer' }} role="button" tabIndex={0} title={`${label} · ${item.kind} · ${item.status}`}
    aria-label={`${item.kind}: ${label}; ${item.status}`} onClick={e => { e.stopPropagation(); data.onSelect?.(item.entity); }} onDoubleClick={e => { e.stopPropagation(); data.onFocus?.(item.id); }}
    onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); data.onSelect?.(item.entity); } if (e.key === 'Escape') { e.stopPropagation(); data.onSelect?.(null); } }}>
    <Handle type="target" position={Position.Top} isConnectable={false} /><Handle type="source" position={Position.Bottom} isConnectable={false} />
    <svg className="ss-diagram-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={diagramIconPath(item.kind)} /></svg>
    <svg width="100%" height="100%" viewBox={`0 0 ${data.box.width} ${data.box.height}`} aria-hidden="true"><Labels labels={data.labels} glyphs={data.glyphs} origin={data.box} /></svg>
    <span className="ss-diagram-sr">{item.status}</span>
  </div>;
});
export const DiagramGroup = memo(function DiagramGroup({ data, selected }) {
  const isUnconnected = data.item.rule === 'presentation_unconnected_v1';
  const presentationCard = data.item.kind === 'presentation_layer' || isUnconnected;
  const iconKind = data.item.kind === 'presentation_layer' ? data.item.label.split(' · ', 1)[0] : data.item.label;
  const interactiveGroup = Boolean(data.onSelectGroup);
  return <div
    className={`ss-diagram-group ${presentationCard ? 'ss-diagram-presentation-card' : ''} ${interactiveGroup ? 'nodrag nopan' : ''} ${selected ? 'is-selected' : ''}`.trim()}
    data-kind={data.item.kind}
    data-category={data.category || undefined}
    style={{ width: data.box.width / 1000, height: data.box.height / 1000, ...(interactiveGroup ? { cursor: 'pointer', pointerEvents: 'auto' } : {}) }}
    role={interactiveGroup ? 'button' : undefined}
    tabIndex={interactiveGroup ? 0 : undefined}
    aria-label={interactiveGroup ? `Inspect ${data.item.label}` : undefined}
    onClick={interactiveGroup ? e => { e.stopPropagation(); data.onSelectGroup(data.item); } : undefined}
    onKeyDown={interactiveGroup ? e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); data.onSelectGroup(data.item); }
      if (e.key === 'Escape') { e.stopPropagation(); data.onSelectGroup(null); }
    } : undefined}
  >
    {presentationCard && <svg className="ss-diagram-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={diagramIconPath(iconKind)} /></svg>}
    <svg width="100%" height="100%" viewBox={`0 0 ${data.box.width} ${data.box.height}`} aria-hidden="true"><Labels labels={data.labels} glyphs={data.glyphs} origin={data.box} /></svg>
    {data.onSelectGroup && <button className="ss-diagram-group-members nodrag nopan" aria-label={`Inspect ${data.item.membership_count} members in ${data.item.label}`} onClick={e => { e.stopPropagation(); data.onSelectGroup(data.item); }}>Members ({data.item.membership_count})</button>}
    {!presentationCard && <button className="ss-diagram-group-toggle nodrag nopan" aria-label={`${data.collapsed ? 'Expand' : 'Collapse'} ${data.item.label}`} onClick={e => { e.stopPropagation(); data.onToggleGroup?.(data.item.id); }}>{data.collapsed ? '+' : '−'}</button>}
    <Handle type="target" position={Position.Top} isConnectable={false} /><Handle type="source" position={Position.Bottom} isConnectable={false} />
  </div>;
});
export const DiagramEdge = memo(function DiagramEdge({ id, data }) {
  return <g aria-label={data.item.label} className="ss-diagram-edge" onClick={event => { event.stopPropagation(); data.onSelectRelationship?.(data.item); }}>
    <defs><marker id={`arrow-${id}`} markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M 0 0 L 8 4 L 0 8" fill="#38bdf8" /></marker></defs>
    {data.route.sections.map((s, i) => <React.Fragment key={i}><path d={'M ' + [s.start, ...s.bends, s.end].map(p => `${p.x / 1000} ${p.y / 1000}`).join(' L ')} fill="none" stroke="transparent" strokeWidth="14" vectorEffect="non-scaling-stroke" pointerEvents="stroke" /><path d={'M ' + [s.start, ...s.bends, s.end].map(p => `${p.x / 1000} ${p.y / 1000}`).join(' L ')} fill="none" stroke="#5dd5ff" strokeWidth="2" vectorEffect="non-scaling-stroke" markerEnd={`url(#arrow-${id})`} /></React.Fragment>)}
    <g transform="scale(0.001)">{data.labels.map(label => <rect key={`label-bg-${label.id}`} x={label.box.x} y={label.box.y} width={label.box.width} height={label.box.height} rx="6000" fill="#0e1622" stroke="#28485e" strokeWidth="900" />)}<Labels labels={data.labels} glyphs={data.glyphs} /></g>
  </g>;
});
const nodeTypes = { diagramNode: DiagramNode, diagramGroup: DiagramGroup }, edgeTypes = { diagramEdge: DiagramEdge };
function Canvas({ spec, layout, viewState, onSelect, onFocus, onToggleGroup, onSelectGroup, onSelectRelationship }) {
  const api = useReactFlow(), fitted = useRef(null), focused = useRef(null);
  const [initialized, setInitialized] = useState(false);
  const geometry = useMemo(() => {
    const result = toReactFlow(spec, layout, { collapsed_groups: viewState.collapsed_groups });
    result.nodes.forEach(n => { n.data = { ...n.data, onSelect, onFocus, onToggleGroup, onSelectGroup }; });
    if (onSelectRelationship) result.edges.forEach(edge => { edge.data = { ...edge.data, onSelectRelationship }; });
    return result;
  }, [spec, layout, viewState.collapsed_groups, onSelect, onFocus, onToggleGroup, onSelectGroup, onSelectRelationship]);
  const neighborhood = useMemo(() => {
    const active =
      spec.template === 'dependency_map' &&
      Boolean(viewState.selected_ref || viewState.selected_group) &&
      viewState.neighborhood_active !== false;
    if (!active) return null;
    return computeOneHopNeighborhood(spec, layout, {
      selectedRef: viewState.selected_ref,
      selectedGroup: viewState.selected_group,
    });
  }, [spec, layout, viewState.selected_ref, viewState.selected_group, viewState.neighborhood_active]);

  // Selection changes only the affected node/edge shells. Keep routes, prepared
  // glyph data and all other node data stable; never rebuild geometry on click.
  const mapped = useMemo(() => {
    let edges = geometry.edges;
    if (viewState.selected_relationship_id) {
      edges = geometry.edges.map(edge => ({
        ...edge,
        style: { opacity: edge.id === viewState.selected_relationship_id ? 1 : 0.14 },
      }));
    } else if (neighborhood) {
      edges = geometry.edges.map(edge => {
        const connected = neighborhood.connectedEdgeIds.has(edge.id);
        return {
          ...edge,
          zIndex: connected ? 10 : 0,
          style: {
            opacity: connected ? 1 : 0.12,
            filter: connected ? 'drop-shadow(0 0 4px #38bdf8)' : undefined,
          },
        };
      });
    }

    const nodes = geometry.nodes.map(node => {
      const isSelected = Boolean(
        (viewState.selected_ref?.id && viewState.selected_ref.id === node.data.item.entity?.id) ||
        (viewState.selected_group?.id && viewState.selected_group.id === node.id)
      );
      if (!neighborhood) {
        return isSelected ? { ...node, selected: true } : node;
      }
      const isNeighbor = neighborhood.neighborVisualIds.has(node.id);
      const nbClass = isSelected
        ? 'ss-nb-selected'
        : isNeighbor
          ? 'ss-nb-neighbor'
          : 'ss-nb-dimmed';
      return {
        ...node,
        selected: isSelected,
        className: [node.className, nbClass].filter(Boolean).join(' '),
      };
    });

    return { edges, nodes };
  }, [geometry, viewState.selected_ref, viewState.selected_group, viewState.selected_relationship_id, neighborhood]);
  const baseKey = `${viewState.base_generation_id}:${viewState.base_digest}`;
  useEffect(() => {
    if (!initialized) return;
    const focus = viewState.focus_visual_id;
    if (focus && focused.current !== focus) {
      const row = [...layout.nodes, ...layout.groups].find(n => n.id === focus.id);
      if (!row) return;
      focused.current = focus;
      api.setCenter((row.box.x + row.box.width / 2) / 1000, (row.box.y + row.box.height / 2) / 1000, { zoom: 1, duration: globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : 200 });
      fitted.current = baseKey; return;
    }
    if (fitted.current !== baseKey) {
      fitted.current = baseKey;
      // A user selection before canvas initialization must not trigger a late fit.
      // Fit the whole graph even on narrow screens; clamping to 0.35 silently
      // put most large diagrams outside the initial viewport.
      if (!viewState.selected_ref) api.fitView({ padding: 0.12, minZoom: 0.1, maxZoom: 1 });
    }
  }, [initialized, baseKey, layout, viewState.focus_visual_id, api]);
  return <ReactFlow nodes={mapped.nodes} edges={mapped.edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} zIndexMode="manual" nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} edgesFocusable={false} elementsSelectable={false} minZoom={0.1} maxZoom={2} onInit={() => setInitialized(true)} onPaneClick={() => onSelect(null)}><Controls position="top-right" showInteractive={false} /></ReactFlow>;
}
export function DiagramCanvas(props) { return <div className="ss-diagram-canvas" aria-label="Architecture diagram"><ReactFlowProvider><Canvas {...props} /></ReactFlowProvider></div>; }
