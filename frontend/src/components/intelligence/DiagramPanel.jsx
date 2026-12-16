import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DiagramView } from '../diagrams/DiagramView.jsx';
import { DiagramCanvas } from '../diagrams/DiagramCanvas.jsx';
import { LocalDiagramInspector } from './LocalDiagramInspector.jsx';
import { OverviewCanvas } from './OverviewCanvas.jsx';
import { ArchitectureEntityBrowser } from './ArchitectureEntityBrowser.jsx';
import { diagramService } from '../../services/diagramService.js';
import { useIntelligenceDiagram, DIAGRAM_TEMPLATES } from '../../hooks/useIntelligenceDiagram.js';
import '../../styles/diagram-workspace.css';

const TEMPLATE_LABELS = {
  system_overview: 'System Overview',
  component_architecture: 'Component Architecture',
  dependency_map: 'Dependency Map',
  data_flow: 'Data Flow',
};
const TEMPLATE_DESCRIPTIONS = {
  system_overview: 'A high-level view of applications, services, and infrastructure.',
  component_architecture: 'Explore the internal structure and components of your applications.',
  dependency_map: 'Explore the dependencies between components and external systems.',
  data_flow: 'Explore evidence-backed data movement between architectural elements.',
};
const TEMPLATE_ICONS = { system_overview: '◫', component_architecture: '◇', dependency_map: '⬡', data_flow: '⇄' };

function getTemplateStatus(deliveryItem, tplSummary) {
  if (tplSummary?.availability === 'READY' || deliveryItem?.state === 'COMPLETED') {
    return { key: 'ready', label: 'Ready' };
  }
  if (deliveryItem?.state === 'QUEUED') return { key: 'queued', label: 'Queued' };
  if (deliveryItem?.state === 'RUNNING' || tplSummary?.availability === 'BUILDING') {
    return { key: 'running', label: 'Running' };
  }
  if (deliveryItem?.state === 'RETRYING') return { key: 'retrying', label: 'Retrying' };
  if (
    deliveryItem?.state === 'FAILED' ||
    deliveryItem?.state === 'CANCELLED' ||
    tplSummary?.availability === 'FAILED'
  ) {
    return { key: 'failed', label: 'Failed' };
  }
  if (deliveryItem?.state === 'PENDING' || tplSummary?.availability === 'WAITING') {
    return { key: 'waiting', label: 'Waiting' };
  }
  return null;
}

function LocalDiagram({ versionId, projectId, template, cache, onSelectSubject }) {
  const [data, setData] = useState(null);
  const [fullLoading, setFullLoading] = useState(false);
  const [fullError, setFullError] = useState(null);
  const fullRequest = useRef(null);
  const scopeRequest = useRef(null);
  const [scopeStack, setScopeStack] = useState([]);
  const [scopeLoading, setScopeLoading] = useState(false);
  const [scopeError, setScopeError] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState(null);
  const [relationship, setRelationship] = useState(null);
  const [groupSelection, setGroupSelection] = useState(null);
  const [groupScope, setGroupScope] = useState(null);
  const [scopePage, setScopePage] = useState(0);
  const [collapsed, setCollapsed] = useState([]);
  const [focus, setFocus] = useState(null);
  const [search, setSearch] = useState('');
  const [detailed, setDetailed] = useState(false);
  const shownSpec = scopeStack.length ? scopeStack[scopeStack.length - 1].spec : data?.spec;
  const scopePageSize = 24;
  const scopePageCount = groupScope ? Math.ceil(groupScope.members.length / scopePageSize) : 0;
  const visibleScope = useMemo(() => groupScope ? { ...groupScope, members: groupScope.members.slice(scopePage * scopePageSize, (scopePage + 1) * scopePageSize) } : null, [groupScope, scopePage]);
  useEffect(() => {
    const controller = new AbortController();
    const key = JSON.stringify([projectId, versionId, template]);
    fullRequest.current?.abort(); fullRequest.current = null; scopeRequest.current?.abort(); scopeRequest.current = null;
    setScopeStack([]); setScopeLoading(false); setScopeError(null);
    setData(null); setError(null); setFullError(null); setFullLoading(false); setSelected(null); setRelationship(null); setGroupSelection(null); setGroupScope(null); setScopePage(0); setCollapsed([]); setFocus(null); setSearch(''); setDetailed(false);
    const cached = cache.current.get(key);
    if (cached) {
      setData(cached);
      return () => { controller.abort(); fullRequest.current?.abort(); scopeRequest.current?.abort(); };
    }
    diagramService.getLocalPreview(versionId, template, { projectId, signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        if (!result?.layout || result.layout.semantic_digest !== result.spec?.semantic_digest) {
          throw new Error('Diagram changed during generation. Refresh and try again.');
        }
        cache.current.set(key, result);
        setData(result);
      })
      .catch(err => { if (!controller.signal.aborted) setError(err?.status === 403 ? 'You do not have access to this diagram.' : err?.status === 504 ? 'Diagram generation took too long. Please try again.' : err?.message === 'Diagram changed during generation. Refresh and try again.' ? err.message : 'The diagram could not be generated. Please try again.'); });
    return () => { controller.abort(); fullRequest.current?.abort(); scopeRequest.current?.abort(); };
  }, [versionId, projectId, template, attempt, cache]);
  const ensureFull = useCallback(async () => {
    if (data?.layout) return data;
    if (!data || fullRequest.current) return null;
    const controller = new AbortController();
    fullRequest.current = controller; setFullLoading(true); setFullError(null);
    try {
      const result = await diagramService.getLocalPreview(versionId, template, { projectId, signal: controller.signal });
      if (controller.signal.aborted) return null;
      if (result.spec.semantic_digest !== data.spec.semantic_digest) throw new Error('Diagram changed during generation. Refresh and try again.');
      cache.current.set(JSON.stringify([projectId, versionId, template]), result);
      setData(result);
      return result;
    } catch (err) {
      if (!controller.signal.aborted) setFullError(err?.message || 'Full diagram generation failed.');
      return null;
    } finally {
      if (fullRequest.current === controller) { fullRequest.current = null; setFullLoading(false); }
    }
  }, [data, cache, projectId, template, versionId]);
  const selectNode = useCallback(ref => { setSelected(ref); setRelationship(null); setGroupSelection(null); }, []);
  const selectRelationship = useCallback(edge => { setRelationship(edge); setSelected(null); setGroupSelection(null); }, []);
  const selectGroup = useCallback(group => { setGroupSelection(group); setSelected(null); setRelationship(null); }, []);
  const toggleGroup = useCallback(id => setCollapsed(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]), []);
  const focusItem = useCallback(async id => {
    if (!await ensureFull()) return;
    setDetailed(true);
    const groups = new Map(data.spec.groups.map(group => [group.id, group]));
    const ancestors = new Set();
    let parent = groups.get(id)?.parent_group_id || data.spec.nodes.find(item => item.id === id)?.group_id;
    while (parent && !ancestors.has(parent)) { ancestors.add(parent); parent = groups.get(parent)?.parent_group_id; }
    setCollapsed(current => current.filter(item => !ancestors.has(item)));
    setFocus({ id, sequence: Date.now() });
  }, [data, ensureFull]);
  const downloadJson = async () => {
    const result = await ensureFull();
    if (!result) return;
    const revokeUrl = URL.revokeObjectURL.bind(URL);
    const url = URL.createObjectURL(new Blob([JSON.stringify({ mode: result.mode, spec: result.spec, layout: result.layout }, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url; link.download = `local-${template}.json`; document.body.appendChild(link); link.click(); link.remove();
    setTimeout(() => revokeUrl(url), 1000);
  };
  const downloadSvg = async () => {
    const result = await ensureFull();
    if (!result) return;
    const link = document.createElement('a');
    link.href = `data:image/svg+xml;base64,${result.svg_base64}`; link.download = `local-${template}.svg`;
    document.body.appendChild(link); link.click(); link.remove();
  };
  const openFull = async () => {
    scopeRequest.current?.abort(); scopeRequest.current = null; setScopeLoading(false);
    if (await ensureFull()) { setScopeStack([]); setGroupScope(null); setDetailed(true); }
  };
  const exploreSubject = async node => {
    if (scopeRequest.current) return;
    if (scopeStack.length >= 16) { setScopeError('Navigation limit reached. Return to an earlier view to continue.'); return; }
    const controller = new AbortController(); scopeRequest.current = controller; setScopeLoading(true); setScopeError(null);
    const view = { root_ids: [node.entity.id], entity_kinds: [], statuses: [], relationship_kinds: [], include_contains: false, depth: 1, direction: template === 'dependency_map' ? 'both' : 'outgoing', collapsed_group_ids: [], selected_entity_ids: [] };
    try {
      const result = await diagramService.getLocalSpec(versionId, template, { projectId, signal: controller.signal, view });
      if (!controller.signal.aborted) { setScopeStack(stack => [...stack, { name: node.name, spec: result.spec }]); setGroupScope(null); setGroupSelection(null); setSelected(null); setRelationship(null); setSearch(''); setDetailed(false); }
    } catch (err) { if (!controller.signal.aborted) setScopeError(err?.message || 'Could not load this entity view.'); }
    finally { if (scopeRequest.current === controller) { scopeRequest.current = null; setScopeLoading(false); } }
  };
  return <section className="local-diagram-workspace" aria-label="Local diagram">
    {!data && !error && <p role="status">Generating diagram…</p>}
    {error && <div role="alert"><p>Local generation failed: {error}</p><button type="button" onClick={() => setAttempt(value => value + 1)}>Retry diagram</button></div>}
    {data && <>
      <div className="diagram-workspace-grid">
        <div className="diagram-workspace-main">
          <header className="diagram-workspace-heading"><div><h2>{TEMPLATE_LABELS[template]}</h2><p>{TEMPLATE_DESCRIPTIONS[template]}</p></div><div className="diagram-workspace-actions"><button type="button" disabled={fullLoading} onClick={downloadSvg}>{!detailed ? 'Download full SVG' : 'Download SVG'}</button><button type="button" disabled={fullLoading} onClick={downloadJson}>{!detailed ? 'Download full JSON' : 'Download JSON'}</button></div></header>
          {fullLoading && <p role="status">Preparing full diagram…</p>}{fullError && <p role="alert">{fullError}</p>}
          {scopeLoading && <p role="status">Loading scoped architecture…</p>}{scopeError && <p role="alert">{scopeError}</p>}
          {template === 'system_overview' && data.spec.view.selected_entity_ids?.length >= 100 && <p className="diagram-workspace-coverage">This overview uses the maximum number of explicitly selected entities. Additional entities may not appear here; browse the canonical model below to explore them.</p>}
          <ArchitectureEntityBrowser versionId={versionId} projectId={projectId} onExplore={exploreSubject} />
          {scopeStack.length > 0 && <div className="diagram-workspace-coverage"><button className="btn-diagram-action" type="button" onClick={() => { scopeRequest.current?.abort(); scopeRequest.current = null; setScopeLoading(false); setScopeError(null); setScopeStack(stack => stack.slice(0, -1)); setGroupScope(null); setGroupSelection(null); setSelected(null); setRelationship(null); setSearch(''); }}>← Previous view</button> Scoped to {scopeStack.map(item => item.name).join(' / ')} · bounded one-hop view</div>}
          <div className="diagram-workspace-search"><label>Search <input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="Find in diagram" /></label><label>{scopeStack.length ? 'Inspect in this view' : 'Jump to'} <select className="local-diagram-jump" value="" onChange={event => { if (!event.target.value) return; if (scopeStack.length) { const node = shownSpec.nodes.find(item => item.id === event.target.value); if (node) selectNode(node.entity); } else focusItem(event.target.value); }}><option value="">Select an element</option>{!scopeStack.length && shownSpec.groups.filter(group => group.label.toLowerCase().includes(search.toLowerCase())).map(group => <option key={group.id} value={group.id}>{group.label}</option>)}{shownSpec.nodes.filter(item => `${item.name} ${item.kind}`.toLowerCase().includes(search.toLowerCase())).map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}</select></label></div>
          {scopeStack.length > 0 && (data.spec.nodes.length > 0 || data.spec.groups.length > 0) && <div className="overview-detail-switch"><button type="button" aria-pressed={!detailed} onClick={() => { scopeRequest.current?.abort(); scopeRequest.current = null; setScopeLoading(false); setScopeError(null); setScopeStack([]); setDetailed(false); setGroupScope(null); setSelected(null); setRelationship(null); setGroupSelection(null); }}>{template === 'system_overview' ? 'System summary' : 'Explore groups'}</button><button type="button" disabled={fullLoading} aria-pressed={detailed} onClick={() => { setSelected(null); setRelationship(null); setGroupSelection(null); openFull(); }}>Full diagram</button></div>}
          {groupScope && !detailed && <div className="diagram-workspace-coverage"><button className="btn-diagram-action" type="button" onClick={() => { setGroupScope(null); setSelected(null); setRelationship(null); }}>← {template === 'system_overview' ? 'System summary' : 'Explore groups'}</button> <span>{groupScope.boundary} / {groupScope.label}{scopePageCount > 1 ? ' · paginated member slice' : ' · cross-boundary connections included'}</span>{scopePageCount > 1 && <div><button className="btn-diagram-action" type="button" disabled={scopePage === 0} onClick={() => { setScopePage(page => page - 1); setSelected(null); setRelationship(null); }}>Previous</button> <span>Page {scopePage + 1} of {scopePageCount} · {groupScope.members.length} members</span> <button className="btn-diagram-action" type="button" disabled={scopePage + 1 >= scopePageCount} onClick={() => { setScopePage(page => page + 1); setSelected(null); setRelationship(null); }}>Next</button></div>}</div>}
          {template === 'dependency_map' && !scopeStack.length && <div className="diagram-workspace-actions" style={{ marginBottom: 8 }}>
            <button type="button" className="btn-diagram-action" disabled={!selected && !groupSelection} onClick={() => {
              const targetId = groupSelection?.id || data.spec.nodes.find(n => n.entity?.id === selected?.id)?.id;
              if (targetId) focusItem(targetId);
            }}>Focus neighborhood</button>
            {(selected || groupSelection) && <button type="button" className="btn-diagram-action" onClick={() => { setSelected(null); setGroupSelection(null); setRelationship(null); }}>Show All</button>}
          </div>}
          {shownSpec.nodes.length || shownSpec.groups.length ? scopeStack.length > 0 && !detailed ? <OverviewCanvas spec={shownSpec} scope={visibleScope} expanded isScopedView onSelect={selectNode} onSelectGroup={selectGroup} onSelectRelationship={selectRelationship} onShowDetails={openFull} /> : <DiagramCanvas spec={data.spec} layout={data.layout} viewState={{ base_generation_id: 'local', base_digest: data.spec.semantic_digest, selected_ref: selected, selected_group: groupSelection, selected_relationship_id: relationship?.id, collapsed_groups: collapsed, focus_visual_id: focus, neighborhood_active: template === 'dependency_map' && Boolean(selected || groupSelection) }} onSelect={selectNode} onSelectRelationship={selectRelationship} onFocus={focusItem} onToggleGroup={toggleGroup} /> : <div className="diagram-workspace-coverage" role="status"><h3>No elements available for this diagram</h3><p>{template === 'data_flow' ? 'No evidence-backed data movement is available in this view. This does not mean the system has no data flows.' : 'This view has no matching architecture data.'} Check the canonical model and analysis diagnostics for incomplete or failed extraction.</p></div>}
          <footer className="diagram-workspace-footer"><span>{scopeStack.length ? 'Loaded scoped view: ' : 'Loaded diagram: '}{shownSpec.nodes.length} entities · {shownSpec.edges.length} connections · {shownSpec.edges.reduce((total, edge) => total + edge.members.length, 0)} relationship records · {shownSpec.coverage.view_state.replaceAll('_', ' ')}</span><div className="diagram-workspace-legend">{shownSpec.legend.slice(0, 4).map(item => <span key={item.id || item.label}>{item.label}</span>)}</div></footer>
          {template === 'system_overview' && <p className="diagram-workspace-coverage">Connections may group multiple recorded relationships at an application boundary. Select a connection to inspect its original records. Additional details remain available in Component Architecture and the canonical model.</p>}
          {shownSpec.coverage.reasons.length > 0 && <p className="diagram-workspace-coverage">Coverage limitations: {shownSpec.coverage.reasons.join(', ')}</p>}
        </div>
        <LocalDiagramInspector spec={detailed ? data.spec : shownSpec} selection={selected} relationship={relationship} groupSelection={groupSelection} onClose={() => { setSelected(null); setRelationship(null); setGroupSelection(null); }} onFocus={scopeStack.length ? undefined : focusItem} onSelectMember={node => selectNode(node.entity)} onExploreGroup={group => { setGroupScope(group); setScopePage(0); setGroupSelection(null); }} onExploreSubject={exploreSubject} onEvidence={onSelectSubject} />
      </div>
      <p className="diagram-workspace-notice">Local interactive diagram · Cached for this session · Not a published artifact.</p>
    </>}
  </section>;
}

export function DiagramPanel({
  versionId,
  projectId,
  onSelectSubject,
  architectureModelUrl,
  delivery = null,
  deliveryLoading = false,
  retrying = false,
  onRetry = null,
  userRole = 'VIEWER',
}) {
  const localCache = useRef(new Map());
  const {
    template,
    templates,
    collection,
    summary,
    selectedGenerationId,
    prepared,
    loading,
    error,
    exportLoading,
    requestView,
    requestMembers,
    exportDiagram,
    switchTemplate,
    switchGeneration,
    refresh,
  } = useIntelligenceDiagram(versionId, { projectId, delivery });

  const activeDeliveryItem = delivery?.diagrams?.find((item) => item.template === template) || null;
  const activeStatus = getTemplateStatus(activeDeliveryItem, summary);
  const canRetryWork = (userRole === 'OWNER' || userRole === 'ADMIN') && Boolean(activeDeliveryItem?.retry_allowed && onRetry);
  const isPipelineManaged = Boolean(
    deliveryLoading || activeDeliveryItem || ['WAITING', 'BUILDING', 'FAILED'].includes(summary?.availability)
  );
  const showLocal = !loading && error && !isPipelineManaged && (
    summary?.availability === 'NOT_SCHEDULED'
  );

  return (
    <div className="intelligence-diagram-panel" role="region" aria-label="Architecture Diagrams">
      {/* Template Navigation Bar */}
      <div className="diagram-template-tabs" role="tablist" aria-label="Diagram Templates">
        {templates.map((tpl) => {
          const isSelected = tpl === template;
          const tplSummary = collection?.items?.find((item) => item.template === tpl) || (isSelected ? summary : null);
          const tplDelivery = delivery?.diagrams?.find((item) => item.template === tpl) || null;
          const tplStatus = getTemplateStatus(tplDelivery, tplSummary);

          return (
            <button
              key={tpl}
              type="button"
              role="tab"
              aria-selected={isSelected}
              className={`template-tab-btn ${isSelected ? 'active' : ''}`}
              onClick={() => switchTemplate(tpl)}
            >
              <span className="template-tab-icon" aria-hidden="true">{TEMPLATE_ICONS[tpl]}</span><span className="template-tab-title">{TEMPLATE_LABELS[tpl] || tpl}</span>
              {tplStatus && (
                <span className={`template-state-badge state-${tplStatus.key}`}>
                  {tplStatus.label}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* Generation & Actions Bar */}
      <div className="diagram-control-toolbar">
        <div className="diagram-meta-group">
          <span className="diagram-active-label">
            Active: <strong>{TEMPLATE_LABELS[template]}</strong>
          </span>

          {summary?.generations && summary.generations.length > 1 && (
            <label className="generation-select-label">
              <span>Generation:</span>
              <select
                value={selectedGenerationId || ''}
                onChange={(e) => switchGeneration(e.target.value)}
                className="generation-dropdown"
              >
                {summary.generations.map((g) => (
                  <option key={g.generation_id} value={g.generation_id}>
                    {g.generation_id.slice(0, 8)}… ({new Date(g.created_at).toLocaleTimeString()})
                  </option>
                ))}
              </select>
            </label>
          )}

          {selectedGenerationId && (
            <span className="generation-pill" title={`Generation ID: ${selectedGenerationId}`}>
              Gen {selectedGenerationId.slice(0, 8)}
            </span>
          )}
        </div>

        <div className="diagram-action-group">
          {!showLocal && <>
          <button
            type="button"
            className="btn-diagram-action"
            disabled={exportLoading || !prepared}
            onClick={() => exportDiagram('svg')}
          >
            {exportLoading ? 'Exporting…' : 'Export SVG'}
          </button>
          <button
            type="button"
            className="btn-diagram-action"
            disabled={exportLoading || !prepared}
            onClick={() => exportDiagram('json')}
          >
            Export JSON
          </button>
          </>}
          <button
            type="button"
            className="btn-diagram-action btn-refresh"
            onClick={refresh}
            title="Refresh diagram view"
          >
            Refresh
          </button>
        </div>
      </div>

      {/* Main Diagram Viewport */}
      <div className="diagram-viewport-container">
        {loading && (
          <div className="diagram-status-placeholder" role="status">
            <span className="spinner-dot" />
            <span>Loading {TEMPLATE_LABELS[template]} diagram…</span>
          </div>
        )}

        {!loading && error && !showLocal && activeStatus && ['waiting', 'queued', 'running', 'retrying'].includes(activeStatus.key) && (
          <div className="diagram-status-placeholder" role="status">
            <span className="spinner-dot" />
            <div>
              <strong>{TEMPLATE_LABELS[template]}: {activeStatus.label}</strong>
              {(activeDeliveryItem?.reason || summary?.reason) && (
                <p>{(activeDeliveryItem?.reason || summary?.reason).replaceAll('_', ' ')}</p>
              )}
            </div>
          </div>
        )}

        {!loading && error && !showLocal && (!activeStatus || !['waiting', 'queued', 'running', 'retrying'].includes(activeStatus.key)) && (
          <div className="diagram-error-card" role="alert">
            <h3>{activeStatus?.key === 'failed' ? `${TEMPLATE_LABELS[template]} Failed` : 'Diagram Unavailable'}</h3>
            <p>{activeDeliveryItem?.reason ? activeDeliveryItem.reason.replaceAll('_', ' ') : error}</p>
            {architectureModelUrl && <p>The existing architecture overview is still available in the <a href={architectureModelUrl}>canonical model</a>.</p>}
            <div className="diagram-error-actions">
              {canRetryWork && (
                <button
                  type="button"
                  className="btn-retry-work"
                  disabled={retrying}
                  onClick={() => onRetry(activeDeliveryItem).catch(() => {})}
                >
                  {retrying ? 'Retrying…' : 'Retry Generation'}
                </button>
              )}
              {activeStatus?.key !== 'failed' && (
                <button type="button" className="btn-retry" onClick={refresh}>
                  Retry Loading
                </button>
              )}
            </div>
          </div>
        )}

        {showLocal && (
          <LocalDiagram versionId={versionId} projectId={projectId} template={template} cache={localCache} onSelectSubject={onSelectSubject} />
        )}

        {!loading && !error && prepared && (
          <>
          {template === 'data_flow' && <p className="diagram-workspace-coverage">Published artifacts may use earlier flow rules. Inspect relationship evidence; static calls and database dependencies do not by themselves prove data movement.</p>}
          <DiagramView
            prepared={prepared}
            versionId={versionId}
            projectId={projectId}
            requestView={requestView}
            requestMembers={requestMembers}
            onSelect={(ref) => onSelectSubject?.(ref)}
            onExport={exportDiagram}
            onError={(err) => console.error('Diagram render error:', err)}
          />
          </>
        )}
      </div>
    </div>
  );
}
export default DiagramPanel;
