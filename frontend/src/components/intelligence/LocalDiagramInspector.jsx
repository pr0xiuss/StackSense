import React from 'react';

const readable = value => String(value || 'unknown').replaceAll('_', ' ');

export function LocalDiagramInspector({ spec, selection, relationship, groupSelection, onClose, onFocus, onSelectMember, onExploreGroup, onExploreSubject, onEvidence }) {
  const node = spec.nodes.find(item => item.entity.id === selection?.id);
  const label = id => relationship?.visualLabels?.[id] || spec.nodes.find(item => item.id === id)?.name || spec.groups.find(item => item.id === id)?.label || 'Unresolved';
  const connected = node ? spec.edges.filter(edge => edge.members.some(member => member.source.id === node.entity.id || member.target.id === node.entity.id)) : [];
  return <aside className="diagram-workspace-inspector" aria-label={relationship ? 'Selected relationship' : groupSelection ? 'Selected group' : 'Selected element'}>
    {relationship ? <>
      <div className="diagram-inspector-heading"><span>Selected relationship</span><button type="button" onClick={onClose} aria-label="Clear selection">×</button></div>
      <h3>{label(relationship.source_visual_id)} <span aria-hidden="true">→</span> {label(relationship.target_visual_id)}</h3>
      <span className="diagram-kind-badge">{readable(relationship.members[0]?.kind)}</span>
      <div className="diagram-inspector-section"><strong>Direction</strong><p>Source → destination</p></div>
      <div className="diagram-inspector-section"><strong>Relationship records</strong><p>{relationship.members.length} {relationship.members.length === 1 ? 'record' : 'records'}</p>{relationship.members.map(member => <details key={member.relationship.id}><summary>{readable(member.kind)} · {readable(member.status)}</summary><p>Original source</p><code>{member.source.logical_id}</code><p>Original target</p><code>{member.target.logical_id}</code><p>Relationship</p><code>{member.relationship.logical_id}</code><p>{member.evidence.length} evidence references</p></details>)}</div>
    </> : groupSelection ? <>
      <div className="diagram-inspector-heading"><span>Presentation group</span><button type="button" onClick={onClose} aria-label="Clear selection">×</button></div>
      <h3>{groupSelection.label}</h3><p>{groupSelection.boundary}</p>
      {onExploreGroup && <button type="button" onClick={() => onExploreGroup(groupSelection)}>Explore group</button>}
      <div className="diagram-inspector-section"><strong>Recorded members ({groupSelection.members.length})</strong>{groupSelection.members.map(member => <div className="diagram-inspector-connection" key={member.id}><span>{member.name}</span><button type="button" onClick={() => onSelectMember(member)}>View details</button></div>)}</div>
      <p className="diagram-inspector-hint">This kind-based grouping is a presentation aid, not a canonical architecture entity.</p>
    </> : node ? <>
      <div className="diagram-inspector-heading"><span>Selected entity</span><button type="button" onClick={onClose} aria-label="Clear selection">×</button></div>
      <h3>{node.name}</h3><span className="diagram-kind-badge">{readable(node.kind)}</span>
      <div className="diagram-inspector-section"><strong>Status</strong><p>{readable(node.status)}</p></div>
      <div className="diagram-inspector-section"><strong>Namespace</strong><p>{node.namespace.join(' / ') || 'Not available'}</p><details><summary>Canonical identifier</summary><code>{node.entity.logical_id}</code></details></div>
      <div className="diagram-inspector-section"><strong>Connections ({connected.length})</strong>{connected.length ? connected.slice(0, 8).map(edge => <div className="diagram-inspector-connection" key={edge.id}><span>{edge.source_visual_id === node.id ? '→' : '←'} {label(edge.source_visual_id === node.id ? edge.target_visual_id : edge.source_visual_id)}</span><small>{edge.label}</small></div>) : <p>No visible connections in this view.</p>}</div>
      <div className="diagram-inspector-section"><strong>Supporting evidence</strong><p>{node.evidence.length} source references</p><div className="diagram-inspector-actions">{onExploreSubject && <button type="button" onClick={() => onExploreSubject(node)}>Explore this entity</button>}{onFocus && <button type="button" onClick={() => onFocus(node.id)}>Focus on map</button>}{onEvidence && <button type="button" onClick={() => onEvidence({ ...node.entity, name: node.name })}>View evidence</button>}</div></div>
    </> : <>
      <div className="diagram-inspector-heading"><span>Diagram overview</span></div><h3>Explore the architecture</h3>
      <p>Select an element or relationship to inspect its canonical identity and supporting information.</p>
      <div className="diagram-inspector-section"><strong>In the loaded detailed view</strong><p>{spec.nodes.length} entities · {spec.edges.length} connections</p><p>Coverage: {readable(spec.coverage.view_state)}</p></div>
      <div className="diagram-inspector-section"><strong>Legend</strong><div className="diagram-legend-list">{spec.legend.map(item => <span key={item.id || item.label}>{item.label}</span>)}</div></div>
      <p className="diagram-inspector-hint">Pan to move · scroll to zoom · double-click an entity to focus</p>
    </>}
  </aside>;
}
