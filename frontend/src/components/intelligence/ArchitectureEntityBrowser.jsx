import React, { useEffect, useMemo, useState } from 'react';
import { architectureService } from '../../services/architectureService.js';
import {
  ARCHITECTURE_CATEGORIES,
  buildProgressiveArchitectureView,
  classifyArchitectureEntities,
  filterClassifiedEntities,
} from '../../services/architectureBrowser.js';

const PAGE_SIZE = 30;
const BOUNDED_BATCH = 100;
const MAX_OVERVIEW_BATCHES = 6;
const SECTION_STEP = 20;

async function fetchBoundedCollection(fetcher, versionId, projectId, signal) {
  const first = await fetcher(versionId, { projectId, limit: BOUNDED_BATCH, offset: 0, signal });
  const items = [...(first.items || [])];
  const total = first.total ?? items.length;
  let offset = BOUNDED_BATCH;
  let batch = 1;
  while (items.length < total && batch < MAX_OVERVIEW_BATCHES && !signal.aborted) {
    const next = await fetcher(versionId, { projectId, limit: BOUNDED_BATCH, offset, signal });
    if (!next.items?.length) break;
    items.push(...next.items);
    offset += BOUNDED_BATCH;
    batch += 1;
  }
  return { items, total };
}

function EntityRow({ item, onExplore }) {
  return (
    <div className="diagram-inspector-connection arch-browser-row">
      <div className="arch-browser-row-main">
        <strong>{item.name}</strong>{' '}
        <small className="arch-browser-kind">({item.kind.replaceAll('_', ' ')})</small>
        {item.owningApp && <span className="arch-browser-badge">{item.owningApp}</span>}
        {item.crossBoundaryCount > 0 && <span className="arch-browser-badge cross">cross-boundary</span>}
        {item.status && item.status !== 'confirmed' && <span className="arch-browser-badge status">{item.status}</span>}
        <div className="arch-browser-sub">
          {item.relationshipSummary}
          {item.relevanceReasons?.length ? ` · ${item.relevanceReasons[0]}` : ''}
        </div>
      </div>
      <button type="button" onClick={() => onExplore({ name: item.name, entity: { id: item.id } })}>
        Explore
      </button>
    </div>
  );
}

export function ArchitectureEntityBrowser({ versionId, projectId, onExplore }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState('architecture');
  const [search, setSearch] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('all');
  const [kindFilter, setKindFilter] = useState('all');
  const [appFilter, setAppFilter] = useState('all');
  const [expandedApps, setExpandedApps] = useState({});
  const [expandedGroups, setExpandedGroups] = useState({});
  const [collapsedTop, setCollapsedTop] = useState({ unclassified: true });
  const [visibleLimits, setVisibleLimits] = useState({});

  const [archData, setArchData] = useState(null);
  const [archError, setArchError] = useState(null);

  const [invOffset, setInvOffset] = useState(0);
  const [invPage, setInvPage] = useState(null);
  const [invError, setInvError] = useState(null);

  useEffect(() => {
    setArchData(null);
    setArchError(null);
    setInvPage(null);
    setInvError(null);
    setInvOffset(0);
    setExpandedApps({});
    setExpandedGroups({});
    setVisibleLimits({});
  }, [versionId, projectId]);

  useEffect(() => {
    if (!open || mode !== 'architecture' || archData) return undefined;
    const controller = new AbortController();
    setArchError(null);
    Promise.all([
      fetchBoundedCollection((v, o) => architectureService.listEntities(v, o), versionId, projectId, controller.signal),
      fetchBoundedCollection((v, o) => architectureService.listRelationships(v, o), versionId, projectId, controller.signal).catch(() => ({ items: [], total: 0 })),
    ])
      .then(([entRes, relRes]) => {
        if (controller.signal.aborted) return;
        const classified = classifyArchitectureEntities(entRes.items, relRes.items);
        setArchData({ items: classified, totalEntities: entRes.total, loadedEntities: entRes.items.length });
      })
      .catch(() => {
        if (!controller.signal.aborted) setArchError('Could not load architecture entities.');
      });
    return () => controller.abort();
  }, [open, mode, archData, versionId, projectId]);

  useEffect(() => {
    if (!open || mode !== 'canonical') return undefined;
    const controller = new AbortController();
    setInvPage(null);
    setInvError(null);
    architectureService
      .listEntities(versionId, {
        projectId,
        limit: PAGE_SIZE,
        offset: invOffset,
        kind: kindFilter !== 'all' ? kindFilter : undefined,
        search: search.trim() || undefined,
        signal: controller.signal,
      })
      .then(page => {
        if (!controller.signal.aborted) setInvPage(page);
      })
      .catch(() => {
        if (!controller.signal.aborted) setInvError('Could not load canonical entities.');
      });
    return () => controller.abort();
  }, [open, mode, invOffset, kindFilter, search, projectId, versionId]);

  const applications = useMemo(() => {
    if (!archData) return [];
    return [...new Set(archData.items.map(i => i.owningApp).filter(Boolean))].sort();
  }, [archData]);

  const kinds = useMemo(() => {
    if (!archData) return [];
    return [...new Set(archData.items.map(i => i.kind).filter(Boolean))].sort();
  }, [archData]);

  const hasActiveFilter = Boolean(search.trim()) || categoryFilter !== 'all' || kindFilter !== 'all' || appFilter !== 'all';

  const filteredArch = useMemo(() => {
    if (!archData) return [];
    return filterClassifiedEntities(archData.items, {
      search,
      category: categoryFilter,
      kind: kindFilter,
      application: appFilter,
    });
  }, [archData, search, categoryFilter, kindFilter, appFilter]);

  const progressive = useMemo(() => {
    if (hasActiveFilter) return null;
    return buildProgressiveArchitectureView(filteredArch);
  }, [filteredArch, hasActiveFilter]);

  const getLimit = key => visibleLimits[key] || SECTION_STEP;
  const showMore = key => setVisibleLimits(prev => ({ ...prev, [key]: (prev[key] || SECTION_STEP) + SECTION_STEP }));
  const toggleApp = appId => setExpandedApps(prev => ({ ...prev, [appId]: !prev[appId] }));
  const toggleSubGroup = key => setExpandedGroups(prev => ({ ...prev, [key]: !prev[key] }));
  const toggleTop = key => setCollapsedTop(prev => ({ ...prev, [key]: !prev[key] }));

  return (
    <details className="diagram-workspace-coverage arch-entity-browser" open={open} onToggle={e => setOpen(e.currentTarget.open)}>
      <summary>Explore architecture &amp; canonical entities</summary>
      <div className="arch-browser-toolbar">
        <div className="overview-detail-switch" role="tablist" aria-label="Entity browser mode">
          <button type="button" role="tab" aria-selected={mode === 'architecture'} aria-pressed={mode === 'architecture'} onClick={() => setMode('architecture')}>
            Architecture Browser
          </button>
          <button type="button" role="tab" aria-selected={mode === 'canonical'} aria-pressed={mode === 'canonical'} onClick={() => { setMode('canonical'); setInvOffset(0); }}>
            All Canonical Entities
          </button>
        </div>
        <div className="arch-browser-filters">
          <input
            type="search"
            aria-label="Search entities"
            placeholder="Search entities across version…"
            value={search}
            onChange={e => { setSearch(e.target.value); setInvOffset(0); }}
          />
          {mode === 'architecture' && (
            <>
              <select aria-label="Filter by category" value={categoryFilter} onChange={e => setCategoryFilter(e.target.value)}>
                <option value="all">All categories</option>
                {ARCHITECTURE_CATEGORIES.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
              </select>
              <select aria-label="Filter by application" value={appFilter} onChange={e => setAppFilter(e.target.value)}>
                <option value="all">All applications</option>
                {applications.map(app => <option key={app} value={app}>{app}</option>)}
                <option value="__unscoped__">Unscoped / shared</option>
              </select>
            </>
          )}
          <select aria-label="Filter by kind" value={kindFilter} onChange={e => { setKindFilter(e.target.value); setInvOffset(0); }}>
            <option value="all">All kinds</option>
            {kinds.map(k => <option key={k} value={k}>{k.replaceAll('_', ' ')}</option>)}
          </select>
        </div>
      </div>

      {mode === 'architecture' && (
        <div className="arch-browser-body">
          {archError && <p role="alert">{archError}</p>}
          {open && !archData && !archError && <p role="status">Classifying architectural entities…</p>}
          {archData && (
            <>
              <p className="arch-browser-meta">
                Exact architecture version · {archData.loadedEntities} of {archData.totalEntities} entities classified.
                {archData.loadedEntities < archData.totalEntities && ' Partial sample loaded; use All Canonical Entities for exhaustive search.'}
              </p>

              {hasActiveFilter && (
                <div className="arch-browser-list">
                  {filteredArch.length === 0 && <p>No entities match the current search or filters.</p>}
                  {filteredArch.slice(0, getLimit('filtered')).map(item => (
                    <EntityRow key={item.id} item={item} onExplore={onExplore} />
                  ))}
                  {filteredArch.length > getLimit('filtered') && (
                    <button type="button" className="btn-diagram-action" onClick={() => showMore('filtered')}>
                      Show more ({filteredArch.length - getLimit('filtered')} remaining)
                    </button>
                  )}
                </div>
              )}

              {!hasActiveFilter && progressive && (
                <>
                  {progressive.appTrees.length > 0 && (
                    <section className="arch-browser-group tier-architecture">
                      <button type="button" className="arch-browser-group-toggle" aria-expanded={!collapsedTop.apps} onClick={() => toggleTop('apps')}>
                        <span>{collapsedTop.apps ? '▸' : '▾'} Applications &amp; Boundaries</span>
                        <span className="compact-overview-edge-count">{progressive.appTrees.length}</span>
                      </button>
                      {!collapsedTop.apps && (
                        <div className="arch-browser-list">
                          {progressive.appTrees.map(({ app, ownedCount, groups }) => {
                            const isAppOpen = Boolean(expandedApps[app.id]);
                            return (
                              <div key={app.id} className="arch-app-tree">
                                <div className="diagram-inspector-connection arch-browser-row">
                                  <div className="arch-browser-row-main">
                                    <strong>{app.name}</strong>{' '}
                                    <small className="arch-browser-kind">({app.kind.replaceAll('_', ' ')})</small>
                                    {app.owningApp && <span className="arch-browser-badge">{app.owningApp}</span>}
                                    {app.status && app.status !== 'confirmed' && <span className="arch-browser-badge status">{app.status}</span>}
                                    <div className="arch-browser-sub">
                                      {app.relationshipSummary} · {ownedCount} owned elements
                                    </div>
                                  </div>
                                  <div className="arch-row-actions">
                                    {groups.length > 0 && (
                                      <button type="button" aria-expanded={isAppOpen} onClick={() => toggleApp(app.id)}>
                                        {isAppOpen ? 'Hide components' : `Inspect components (${ownedCount})`}
                                      </button>
                                    )}
                                    <button type="button" onClick={() => onExplore({ name: app.name, entity: { id: app.id } })}>
                                      Explore
                                    </button>
                                  </div>
                                </div>
                                {isAppOpen && (
                                  <div className="arch-app-children">
                                    {groups.map(sub => {
                                      const subKey = `${app.id}:${sub.id}`;
                                      const subOpen = sub.id === 'details' ? Boolean(expandedGroups[subKey]) : expandedGroups[subKey] !== false;
                                      const limit = getLimit(subKey);
                                      return (
                                        <div key={subKey} className="arch-sub-group">
                                          <button type="button" className="arch-browser-group-toggle" aria-expanded={subOpen} onClick={() => toggleSubGroup(subKey)}>
                                            <span>{subOpen ? '▾' : '▸'} {sub.label}</span>
                                            <span className="compact-overview-edge-count">{sub.items.length}</span>
                                          </button>
                                          {subOpen && (
                                            <div className="arch-browser-list">
                                              {sub.items.slice(0, limit).map(child => (
                                                <EntityRow key={child.id} item={child} onExplore={onExplore} />
                                              ))}
                                              {sub.items.length > limit && (
                                                <button type="button" className="btn-diagram-action" onClick={() => showMore(subKey)}>
                                                  Show more ({sub.items.length - limit} remaining)
                                                </button>
                                              )}
                                            </div>
                                          )}
                                        </div>
                                      );
                                    })}
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </section>
                  )}

                  {progressive.infraAndExternal.length > 0 && (
                    <section className="arch-browser-group tier-architecture">
                      <button type="button" className="arch-browser-group-toggle" aria-expanded={!collapsedTop.infra} onClick={() => toggleTop('infra')}>
                        <span>{collapsedTop.infra ? '▸' : '▾'} Infrastructure &amp; External Systems</span>
                        <span className="compact-overview-edge-count">{progressive.infraAndExternal.length}</span>
                      </button>
                      {!collapsedTop.infra && (
                        <div className="arch-browser-list">
                          {progressive.infraAndExternal.slice(0, getLimit('infra')).map(item => (
                            <EntityRow key={item.id} item={item} onExplore={onExplore} />
                          ))}
                          {progressive.infraAndExternal.length > getLimit('infra') && (
                            <button type="button" className="btn-diagram-action" onClick={() => showMore('infra')}>
                              Show more ({progressive.infraAndExternal.length - getLimit('infra')} remaining)
                            </button>
                          )}
                        </div>
                      )}
                    </section>
                  )}

                  {progressive.highImpactWorkersAndServices.length > 0 && (
                    <section className="arch-browser-group tier-architecture">
                      <button type="button" className="arch-browser-group-toggle" aria-expanded={!collapsedTop.highImpact} onClick={() => toggleTop('highImpact')}>
                        <span>{collapsedTop.highImpact ? '▸' : '▾'} High-Impact Services &amp; Workers</span>
                        <span className="compact-overview-edge-count">{progressive.highImpactWorkersAndServices.length}</span>
                      </button>
                      {!collapsedTop.highImpact && (
                        <div className="arch-browser-list">
                          {progressive.highImpactWorkersAndServices.slice(0, getLimit('highImpact')).map(item => (
                            <EntityRow key={item.id} item={item} onExplore={onExplore} />
                          ))}
                          {progressive.highImpactWorkersAndServices.length > getLimit('highImpact') && (
                            <button type="button" className="btn-diagram-action" onClick={() => showMore('highImpact')}>
                              Show more ({progressive.highImpactWorkersAndServices.length - getLimit('highImpact')} remaining)
                            </button>
                          )}
                        </div>
                      )}
                    </section>
                  )}

                  {progressive.unclassified.length > 0 && (
                    <section className="arch-browser-group tier-unclassified">
                      <button type="button" className="arch-browser-group-toggle" aria-expanded={!collapsedTop.unclassified} onClick={() => toggleTop('unclassified')}>
                        <span>{collapsedTop.unclassified ? '▸' : '▾'} Unresolved / Unclassified</span>
                        <span className="compact-overview-edge-count">{progressive.unclassified.length}</span>
                      </button>
                      {!collapsedTop.unclassified && (
                        <div className="arch-browser-list">
                          {progressive.unclassified.slice(0, getLimit('unclassified')).map(item => (
                            <EntityRow key={item.id} item={item} onExplore={onExplore} />
                          ))}
                        </div>
                      )}
                    </section>
                  )}
                </>
              )}
            </>
          )}
        </div>
      )}

      {mode === 'canonical' && (
        <div className="arch-browser-body">
          <p className="arch-browser-meta">Exact architecture version · {PAGE_SIZE} entities per page · Complete canonical inventory.</p>
          {invError && <p role="alert">{invError}</p>}
          {open && !invPage && !invError && <p role="status">Loading canonical entities…</p>}
          {invPage && (
            <>
              <div className="diagram-inspector-section">
                {invPage.items.length === 0 && <p>No canonical entities match your query.</p>}
                {invPage.items.map(item => (
                  <div className="diagram-inspector-connection" key={item.id}>
                    <span>
                      {item.name} <small>({item.kind.replaceAll('_', ' ')})</small>
                      {item.metadata?.application_namespace ? ` · ${item.metadata.application_namespace}` : ''}
                    </span>
                    <button type="button" onClick={() => onExplore({ name: item.name, entity: { id: item.id } })}>
                      Explore
                    </button>
                  </div>
                ))}
              </div>
              <div className="arch-browser-pager">
                <button type="button" disabled={invOffset === 0} onClick={() => setInvOffset(o => Math.max(0, o - PAGE_SIZE))}>
                  Previous entities
                </button>{' '}
                <span>
                  {invPage.total ? invOffset + 1 : 0}–{Math.min(invOffset + invPage.items.length, invPage.total)} of {invPage.total}
                </span>{' '}
                <button type="button" disabled={invOffset + invPage.items.length >= invPage.total} onClick={() => setInvOffset(o => o + PAGE_SIZE)}>
                  Next entities
                </button>
              </div>
            </>
          )}
        </div>
      )}
    </details>
  );
}
