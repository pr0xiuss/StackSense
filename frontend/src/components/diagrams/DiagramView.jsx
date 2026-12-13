import React, { useCallback, useEffect, useRef, useState } from 'react';
import { DiagramCanvas } from './DiagramCanvas.jsx';
import { DiagramInspector } from './DiagramInspector.jsx';
import { useDiagramView } from '../../hooks/useDiagramView.js';
import { validateMemberPage } from '../../contracts/diagramContracts.js';
import '../../styles/diagrams.css';

export function DiagramView({ prepared, requestView, requestMembers, onSelect, onExport, onError }) {
  const view = useDiagramView(prepared, requestView, onError), { state } = view;
  const [tab, setTab] = useState('map'), [list, setList] = useState('entities'), [page, setPage] = useState(0), [query, setQuery] = useState('');
  const [members, setMembers] = useState(null), [membersBusy, setMembersBusy] = useState(false), [selectedGroup, setSelectedGroup] = useState(null), [selectedRelationship, setSelectedRelationship] = useState(null);
  const selectedKey = `${state.base_generation_id}:${state.selected_ref?.id ?? ''}:${selectedGroup?.id ?? ''}:${selectedRelationship?.id ?? ''}`;
  const current = useRef(selectedKey); current.current = selectedKey;
  useEffect(() => { view.membersPending.current?.abort(); setMembers(null); setMembersBusy(false); }, [selectedKey]);
  useEffect(() => { setSelectedGroup(null); }, [state.base_generation_id, state.spec?.diagram_id]);
  useEffect(() => { setPage(0); }, [list, query, state.spec]);
  const select = useCallback(ref => { setSelectedRelationship(null); setSelectedGroup(null); view.select(ref); onSelect?.(ref); }, [view.select, onSelect]);
  const selectGroup = useCallback(group => { setMembers(null); setSelectedRelationship(null); setSelectedGroup(group); view.select(null); }, [view.select]);
  const focus = id => { setTab('map'); view.focus(id); };
  async function loadMembers(cursor = null) {
    if (!state.selected_ref && !selectedGroup) return;
    view.membersPending.current?.abort();
    const controller = new AbortController(); view.membersPending.current = controller;
    const expected = current.current;
    setMembersBusy(true);
    try {
      const result = await requestMembers({ generation_id: state.base_generation_id, group_id: selectedGroup?.id || null, entity_id: selectedGroup ? null : state.selected_ref.id, limit: 20, cursor }, controller.signal);
      if (controller.signal.aborted || expected !== current.current) return;
      if ((result.group_id || null) !== (selectedGroup?.id || null)) throw new Error('group membership scope mismatch');
      setMembers(validateMemberPage(result, state.base_generation_id, state.base_digest, 20));
    } catch (error) {
      if (!controller.signal.aborted && expected === current.current) onError?.({ error: { code: 'diagram_internal_error', message: 'Evidence could not be loaded.', details: { dimension: null, actual: null, limit: null, request_id: null } } });
    } finally { if (!controller.signal.aborted && expected === current.current) setMembersBusy(false); }
  }
  if (state.error && !state.ready) return <section className="ss-diagram" role="alert">Diagram data could not be validated.</section>;
  if (!state.ready) return <section className="ss-diagram" role="status">Preparing diagram…</section>;
  const { spec, layout } = state;
  const summaryElements = spec.nodes.length + spec.groups.length;
  const groupedConnections = layout.presentation?.edges?.length ?? spec.edges.length;
  const records = list === 'entities' ? spec.nodes : spec.edges;
  const filtered = records.filter(row => (row.name || row.label).toLowerCase().includes(query.toLowerCase()));
  const rows = filtered.slice(page * 20, (page + 1) * 20);
  function expand() {
    if (!state.selected_ref) return;
    view.derive({ root_ids: [state.selected_ref.id], entity_kinds: [], statuses: [], relationship_kinds: [], include_contains: false, depth: 1, direction: 'outgoing', collapsed_group_ids: [], selected_entity_ids: [] });
  }
  const relationshipMembers = selectedRelationship?.canonicalMembers || selectedRelationship?.members || [];
  const inspector = selectedGroup ? (
    <aside className="ss-diagram-inspector" aria-label="Presentation group members">
      <div className="ss-diagram-heading"><h3>{selectedGroup.label}</h3><button type="button" onClick={() => selectGroup(null)}>Close</button></div>
      <p>{selectedGroup.membership_count} canonical entities retained in this presentation group.</p>
      {membersBusy && <p role="status">Loading members…</p>}
      {members?.items?.length > 0 && <ul>{members.items.map(item => <li key={`${item.record.record_type}:${item.record.id}`}><button type="button" onClick={() => select(item.record)}>Open {item.record.record_type} {item.record.logical_id}</button>{item.reason && ` · ${item.reason.replaceAll('_', ' ')}`}</li>)}</ul>}
      {members?.next_cursor && <button type="button" disabled={membersBusy} onClick={() => loadMembers(members.next_cursor)}>Load more members</button>}
    </aside>
  ) : selectedRelationship ? (
    <aside className="ss-diagram-inspector" aria-label="Canonical relationship members">
      <div className="ss-diagram-heading"><h3>{selectedRelationship.label}</h3><button type="button" onClick={() => setSelectedRelationship(null)}>Close</button></div>
      <p>{selectedRelationship.kind || relationshipMembers[0]?.kind} · {relationshipMembers.length} canonical relationship{relationshipMembers.length === 1 ? '' : 's'} · {selectedRelationship.mixed_status ? 'mixed statuses' : selectedRelationship.statuses?.[0]?.status || relationshipMembers[0]?.status}</p>
      <ul>{relationshipMembers.map(member => <li key={member.relationship.id}><strong>{member.status}</strong> · {member.source.logical_id} → {member.target.logical_id}<br /><code>{member.relationship.logical_id}</code>{member.evidence.length > 0 && <details><summary>{member.evidence.length} evidence reference{member.evidence.length === 1 ? '' : 's'}</summary>{member.evidence.map(ref => <code key={ref.id}>{ref.logical_id}{' '}</code>)}</details>}</li>)}</ul>
    </aside>
  ) : (
    <DiagramInspector key={selectedKey} selection={state.selected_ref} spec={spec} members={members} busy={membersBusy} onClose={() => select(null)} onFocus={view.focus} onRequestMembers={loadMembers} />
  );
  return <section className="ss-diagram" aria-label="Diagram viewer" onKeyDown={e => { if (e.key === 'Escape') select(null); }}>
    <header className="ss-diagram-toolbar"><div><h2>{spec.template.replaceAll('_', ' ')}</h2><p>{summaryElements} summary elements · {groupedConnections} grouped connections · {spec.coverage.view_state.replaceAll('_', ' ')}</p></div>
      <div className="ss-diagram-actions"><button onClick={() => onExport?.('json')}>Export JSON</button><button onClick={() => onExport?.('svg')}>Export SVG</button></div>
    </header>
    <p className="ss-diagram-muted">{spec.legend.map(l => l.label).join(' · ')}{spec.coverage.reasons.length > 0 && ` · Omissions: ${spec.coverage.reasons.join(', ')}`}</p>
    <div role="tablist" aria-label="Diagram presentation" className="ss-diagram-tabs"><button role="tab" aria-selected={tab === 'map'} onClick={() => setTab('map')}>Diagram map</button><button role="tab" aria-selected={tab === 'list'} onClick={() => setTab('list')}>Structured list</button></div>
    {state.error && <p role="alert">The requested view could not be prepared. The previous view is retained.</p>}
    {state.busy && <p role="status">Preparing view…</p>}
    <div className="ss-diagram-map-layout" hidden={tab !== 'map'}><div>
      <div className="ss-diagram-actions"><button disabled={!state.selected_ref || state.busy} onClick={expand}>Focus neighborhood</button></div>
      {spec.nodes.length || spec.groups.length ? <DiagramCanvas spec={spec} layout={layout} viewState={{ ...state, selected_relationship_id: selectedRelationship?.id }} onSelect={select} onSelectRelationship={setSelectedRelationship} onFocus={view.focus} onToggleGroup={view.toggleGroup} onSelectGroup={selectGroup} /> : <div className="ss-diagram-empty">{spec.template === 'data_flow' ? 'No established static data flow in this view.' : 'No elements match this view.'}</div>}
    </div>{inspector}</div>
    {tab === 'list' && <div className="ss-diagram-list">
      <div className="ss-diagram-toolbar"><div className="ss-diagram-tabs"><button aria-pressed={list === 'entities'} onClick={() => setList('entities')}>Entities ({spec.nodes.length})</button><button aria-pressed={list === 'relationships'} onClick={() => setList('relationships')}>Relationships ({spec.edges.length})</button></div><label>Filter <input value={query} onChange={e => setQuery(e.target.value)} /></label></div>
      <p className="ss-diagram-muted">Browsing this bounded diagram, not the full repository.</p>
      <div className="ss-diagram-table-scroll"><table><thead><tr><th>Name / relationship</th><th>Kind / status</th><th>Canonical reference</th><th>Actions</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td>{row.name || row.label}</td><td>{row.kind || row.members[0]?.kind}<br />{row.status || row.members[0]?.status}</td><td><details><summary>Show identifier</summary><code>{row.entity?.logical_id || row.members.map(m => m.relationship.logical_id).join('\n')}</code></details></td><td><div className="ss-diagram-actions">{row.entity && <button onClick={() => select(row.entity)}>Select</button>}<button onClick={() => { if (row.entity) select(row.entity); focus(row.entity ? row.id : row.source_visual_id); }}>View on map</button></div></td></tr>)}</tbody></table></div>
      {filtered.length === 0 && <p>No matching records.</p>}
      <nav aria-label="Diagram list pagination" className="ss-diagram-actions"><button disabled={page === 0} onClick={() => setPage(p => p - 1)}>Previous</button><span>Page {page + 1} of {Math.max(1, Math.ceil(filtered.length / 20))}</span><button disabled={(page + 1) * 20 >= filtered.length} onClick={() => setPage(p => p + 1)}>Next</button></nav>
    </div>}
    {layout.limitations.length > 0 && (
      <details className="ss-diagram-notice"><summary>Layout notices</summary>{layout.limitations.map(text => <p key={text}>{text}</p>)}</details>
    )}
  </section>;
}
