import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DiagramCanvas } from './DiagramCanvas.jsx';
import { DiagramInspector } from './DiagramInspector.jsx';
import { useDiagramView } from '../../hooks/useDiagramView.js';
import { validateMemberPage } from '../../contracts/diagramContracts.js';
import { computeOneHopNeighborhood } from '../../services/diagramNeighborhood.js';
import '../../styles/diagrams.css';

export function DiagramView({ prepared, requestView, requestMembers, onSelect, onExport, onError, versionId = null, projectId = null }) {
  const view = useDiagramView(prepared, requestView, onError), { state } = view;
  const [tab, setTab] = useState('map'), [list, setList] = useState('entities'), [page, setPage] = useState(0), [query, setQuery] = useState('');
  const [members, setMembers] = useState(null), [membersBusy, setMembersBusy] = useState(false), [selectedGroup, setSelectedGroup] = useState(null), [selectedRelationship, setSelectedRelationship] = useState(null);
  const [neighborhoodFocus, setNeighborhoodFocus] = useState(false);
  const selectedKey = `${state.base_generation_id}:${state.selected_ref?.id ?? ''}:${selectedGroup?.id ?? ''}:${selectedRelationship?.id ?? ''}`;
  const current = useRef(selectedKey); current.current = selectedKey;
  useEffect(() => { view.membersPending.current?.abort(); setMembers(null); setMembersBusy(false); }, [selectedKey]);
  useEffect(() => { setSelectedGroup(null); setNeighborhoodFocus(false); }, [state.base_generation_id, state.spec?.diagram_id]);
  useEffect(() => { setPage(0); }, [list, query, state.spec]);
  const select = useCallback(ref => {
    setSelectedRelationship(null);
    setSelectedGroup(null);
    if (!ref) setNeighborhoodFocus(false);
    view.select(ref);
    onSelect?.(ref);
  }, [view.select, onSelect]);
  const selectGroup = useCallback(group => {
    setMembers(null);
    setSelectedRelationship(null);
    setSelectedGroup(group);
    if (!group) setNeighborhoodFocus(false);
    view.select(null);
    onSelect?.(null);
  }, [view.select, onSelect]);
  const selectRelationship = useCallback(rel => {
    setMembers(null);
    setSelectedGroup(null);
    if (!rel) setNeighborhoodFocus(false);
    view.select(null);
    onSelect?.(null);
    setSelectedRelationship(rel);
  }, [view.select, onSelect]);
  const focus = id => { setTab('map'); view.focus(id); };
  const activeNeighborhood = useMemo(() => {
    if (state.spec?.template !== 'dependency_map' || (!state.selected_ref && !selectedGroup)) return null;
    return computeOneHopNeighborhood(state.spec, state.layout, {
      selectedRef: state.selected_ref,
      selectedGroup,
    });
  }, [state.spec, state.layout, state.selected_ref, selectedGroup]);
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
      const pageResult = validateMemberPage(result, state.base_generation_id, state.base_digest, 20);
      setMembers(prev => {
        if (cursor && prev) {
          const seen = new Set(prev.items.map(i => i.record?.id));
          return {
            ...pageResult,
            items: [...prev.items, ...pageResult.items.filter(i => !seen.has(i.record?.id))],
          };
        }
        return pageResult;
      });
    } catch (error) {
      if (!controller.signal.aborted && expected === current.current) onError?.({ error: { code: 'diagram_internal_error', message: 'Evidence could not be loaded.', details: { dimension: null, actual: null, limit: null, request_id: null } } });
    } finally { if (!controller.signal.aborted && expected === current.current) setMembersBusy(false); }
  }
  useEffect(() => {
    if (
      state.ready &&
      selectedGroup &&
      selectedGroup.membership_count !== 0 &&
      !members &&
      !membersBusy &&
      requestMembers
    ) {
      loadMembers();
    }
  }, [state.ready, selectedGroup?.id, selectedGroup?.membership_count]);

  if (state.error && !state.ready) return <section className="ss-diagram" role="alert">Diagram data could not be validated.</section>;
  if (!state.ready) return <section className="ss-diagram" role="status">Preparing diagram…</section>;
  const { spec, layout } = state;
  const summaryElements = spec.nodes.length + spec.groups.length;
  const groupedConnections = layout.presentation?.edges?.length ?? spec.edges.length;
  const records = list === 'entities' ? spec.nodes : spec.edges;
  const filtered = records.filter(row => (row.name || row.label).toLowerCase().includes(query.toLowerCase()));
  const rows = filtered.slice(page * 20, (page + 1) * 20);
  const isDependencyMap = spec.template === 'dependency_map';

  function expand() {
    if (isDependencyMap) {
      if (!state.selected_ref && !selectedGroup) return;
      setNeighborhoodFocus(true);
      const targetVisualId = selectedGroup?.id || spec.nodes.find(n => n.entity?.id === state.selected_ref?.id)?.id;
      if (targetVisualId) view.focus(targetVisualId);
      return;
    }
    if (!state.selected_ref) return;
    view.derive({ root_ids: [state.selected_ref.id], entity_kinds: [], statuses: [], relationship_kinds: [], include_contains: false, depth: 1, direction: 'outgoing', collapsed_group_ids: [], selected_entity_ids: [] });
  }
  function clearNeighborhood() {
    setNeighborhoodFocus(false);
    select(null);
  }
  const inspector = (
    <DiagramInspector
      key={selectedKey}
      selection={state.selected_ref}
      selectedGroup={selectedGroup}
      selectedRelationship={selectedRelationship}
      spec={spec}
      members={members}
      membersBusy={membersBusy}
      versionId={versionId}
      projectId={projectId}
      onClose={() => {
        select(null);
        setSelectedGroup(null);
        setSelectedRelationship(null);
      }}
      onFocus={view.focus}
      onRequestMembers={loadMembers}
      onSelectGroup={selectGroup}
    />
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
      <div className="ss-diagram-actions">
        <button
          type="button"
          disabled={isDependencyMap ? (!state.selected_ref && !selectedGroup) || state.busy : !state.selected_ref || state.busy}
          aria-pressed={isDependencyMap ? neighborhoodFocus : undefined}
          onClick={expand}
        >
          Focus neighborhood
        </button>
        {isDependencyMap && (state.selected_ref || selectedGroup || neighborhoodFocus) && (
          <button type="button" onClick={clearNeighborhood}>
            Show All
          </button>
        )}
        {isDependencyMap && activeNeighborhood && (
          <span className="ss-diagram-muted" role="status">
            1-hop neighborhood · {activeNeighborhood.neighborVisualIds.size} elements · {activeNeighborhood.connectedEdgeIds.size} connections
            {activeNeighborhood.connectedEdgeIds.size === 0 ? ' (isolated element)' : ''}
          </span>
        )}
      </div>
      {spec.nodes.length || spec.groups.length ? <DiagramCanvas spec={spec} layout={layout} viewState={{ ...state, selected_group: selectedGroup, selected_relationship_id: selectedRelationship?.id, neighborhood_active: isDependencyMap && Boolean(state.selected_ref || selectedGroup) }} onSelect={select} onSelectRelationship={selectRelationship} onFocus={view.focus} onToggleGroup={view.toggleGroup} onSelectGroup={selectGroup} /> : <div className="ss-diagram-empty">{spec.template === 'data_flow' ? 'No established static data flow in this view.' : 'No elements match this view.'}</div>}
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
