import React, { useState, useMemo } from 'react';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function formatLabel(raw) {
  if (!raw || typeof raw !== 'string') return '';
  return raw.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function fallbackUriLabel(uri) {
  if (!uri || typeof uri !== 'string') return 'Unknown';
  if (!uri.includes('://')) return uri;
  const tail = decodeURIComponent(uri.split('/').pop() || '').split('~')[0];
  return tail.split('/').pop() || uri;
}

function formatNamespace(ns, meta) {
  const raw = meta?.application_namespace || (Array.isArray(ns) ? ns.join('.') : ns);
  if (!raw || typeof raw !== 'string') return null;
  const cleaned = raw.replace(/^application\./, '').replace(/^root:/, '');
  if (!cleaned || cleaned === 'repository_root') return null;
  if (cleaned === 'fastapi') return 'FastAPI application';
  if (cleaned === 'express') return 'Express application';
  if (cleaned === 'react') return 'React application';
  if (cleaned === 'django') return 'Django application';
  return cleaned;
}

function deriveSubjectSubtitle(subject) {
  const meta = subject?.metadata || {};
  const parts = [];
  if (meta.framework) parts.push(formatLabel(meta.framework));
  if (meta.database_engine) parts.push(formatLabel(meta.database_engine));
  if (meta.infrastructure_kind && !parts.length) parts.push(formatLabel(meta.infrastructure_kind));
  if (meta.architectural_role) parts.push(formatLabel(meta.architectural_role));
  return parts.join(' · ') || null;
}

function extractPathFromSubject(subject) {
  if (subject?.metadata?.path) return subject.metadata.path;
  const lid = subject?.logical_id;
  if (typeof lid === 'string' && lid.startsWith('architecture://')) {
    const tail = decodeURIComponent(lid.split('/').pop() || '').split('~')[0];
    if (tail.includes('/') || /\.[a-z0-9]{1,6}$/i.test(tail)) return tail;
  }
  return null;
}

export function KnowledgePanel({
  candidateQuery = '',
  setCandidateQuery,
  candidateResults = null,
  candidateLoading = false,
  candidateError = null,
  onSearchCandidates,
  ambiguityCandidates = null,
  selectedSubject = null,
  onSelectEntity,
  onClearSelection,
  knowledgeLoading = false,
  knowledgeError = null,
  knowledgeTab = 'relationships',
  onTabChange,
  relationshipsState = {},
  dependenciesState = {},
  dependentsState = {},
  containmentState = {},
  pathsState = {},
  entityEvidenceState = {},
  onLoadTab,
  onQueryPaths,
  contextBundle = null,
  onCloseContext,
  contextLoading = false,
  contextError = null,
  onAssembleContext,
  onOpenEvidence,
  graphUrl = null,
  architectureModelUrl = null,
  cameFromSearch = false,
  onBackToSearch,
}) {
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [relKindFilter, setRelKindFilter] = useState('');
  const [relStatusFilter, setRelStatusFilter] = useState('');
  const [relOutPage, setRelOutPage] = useState(0);
  const [relInPage, setRelInPage] = useState(0);
  const [inspectedRel, setInspectedRel] = useState(null);
  const [depSubTab, setDepSubTab] = useState('dependencies'); // 'dependencies' | 'dependents'
  const [depPage, setDepPage] = useState(0);
  const [compKindFilter, setCompKindFilter] = useState('');
  const [compPage, setCompPage] = useState(0);
  const [evPolarityFilter, setEvPolarityFilter] = useState('');
  const [evStrengthFilter, setEvStrengthFilter] = useState('');
  const PAGE_SIZE = 10;
  const [bundleSection, setBundleSection] = useState('subjects');
  const [bundleMinimized, setBundleMinimized] = useState(false);
  const [bundleShowAll, setBundleShowAll] = useState(false);
  const [copiedId, setCopiedId] = useState(false);
  const [copiedBundle, setCopiedBundle] = useState(false);

  const handleCandidateSubmit = (e) => {
    e.preventDefault();
    const q = (candidateQuery || '').trim();
    if (!q) return;
    if (UUID_RE.test(q)) {
      onSelectEntity?.({ record_id: q, selector_type: 'record_id' });
    } else if (q.startsWith('architecture://')) {
      onSelectEntity?.({ logical_id: q, selector_type: 'logical_id' });
    } else {
      onSearchCandidates?.(q);
    }
  };

  // Relationships data & filtering
  const allRelationships = relationshipsState?.data?.relationships || [];
  const availableRelKinds = useMemo(
    () => Array.from(new Set(allRelationships.map((r) => r.kind).filter(Boolean))).sort(),
    [allRelationships]
  );
  const filteredRelationships = useMemo(() => {
    return allRelationships.filter((r) => {
      if (relKindFilter && r.kind !== relKindFilter) return false;
      if (relStatusFilter && r.status !== relStatusFilter) return false;
      return true;
    });
  }, [allRelationships, relKindFilter, relStatusFilter]);

  const outgoingRels = useMemo(
    () => filteredRelationships.filter((r) => r.source_logical_id === selectedSubject?.logical_id),
    [filteredRelationships, selectedSubject?.logical_id]
  );
  const incomingRels = useMemo(
    () => filteredRelationships.filter((r) => r.target_logical_id === selectedSubject?.logical_id),
    [filteredRelationships, selectedSubject?.logical_id]
  );

  // Dependencies / Dependents data (with canonical fallback if graph is unavailable)
  const fallbackDeps = useMemo(
    () => allRelationships.filter((r) => r.source_logical_id === selectedSubject?.logical_id && r.kind !== 'contains'),
    [allRelationships, selectedSubject?.logical_id]
  );
  const fallbackDependents = useMemo(
    () => allRelationships.filter((r) => r.target_logical_id === selectedSubject?.logical_id && r.kind !== 'contains'),
    [allRelationships, selectedSubject?.logical_id]
  );

  const activeDepState = depSubTab === 'dependencies' ? dependenciesState : dependentsState;
  const activeDepFacts = (activeDepState?.data?.facts || []).filter(
    (f) => f.logical_id !== selectedSubject?.logical_id
  );
  const activeDepRels = activeDepState?.data?.relationships || [];

  // Components / Containment data (with canonical contains fallback if graph is unavailable)
  const containmentFacts = (containmentState?.data?.facts || []).filter(
    (f) => f.logical_id !== selectedSubject?.logical_id
  );
  const fallbackContainsRels = useMemo(
    () => allRelationships.filter((r) => r.source_logical_id === selectedSubject?.logical_id && r.kind === 'contains'),
    [allRelationships, selectedSubject?.logical_id]
  );
  const componentItems = useMemo(() => {
    if (containmentFacts.length > 0) {
      return containmentFacts.map((f) => ({
        record_id: f.record_id,
        logical_id: f.logical_id,
        name: f.name,
        kind: f.kind,
        status: f.status,
        evidence_count: f.evidence_count,
      }));
    }
    if (containmentState?.graphUnavailable) {
      return fallbackContainsRels.map((r) => ({
        record_id: r.target_id,
        logical_id: r.target_logical_id,
        name: r.target_name || fallbackUriLabel(r.target_logical_id),
        kind: r.target_kind || 'component',
        status: r.status,
        evidence_count: r.evidence_references?.length ?? 0,
      }));
    }
    return [];
  }, [containmentFacts, containmentState?.graphUnavailable, fallbackContainsRels]);

  const availableCompKinds = useMemo(
    () => Array.from(new Set(componentItems.map((c) => c.kind).filter(Boolean))).sort(),
    [componentItems]
  );
  const filteredComponents = useMemo(
    () => (compKindFilter ? componentItems.filter((c) => c.kind === compKindFilter) : componentItems),
    [componentItems, compKindFilter]
  );

  // Evidence filtering
  const rawEvidenceItems = entityEvidenceState?.page?.items || [];
  const availableStrengths = useMemo(
    () => Array.from(new Set(rawEvidenceItems.map((ev) => ev.strength).filter(Boolean))).sort(),
    [rawEvidenceItems]
  );
  const filteredEvidence = useMemo(() => {
    return rawEvidenceItems.filter((ev) => {
      if (evPolarityFilter && ev.polarity !== evPolarityFilter) return false;
      if (evStrengthFilter && ev.strength !== evStrengthFilter) return false;
      return true;
    });
  }, [rawEvidenceItems, evPolarityFilter, evStrengthFilter]);

  const relCountDisplay = relationshipsState?.loadedForId === selectedSubject?.record_id
    ? allRelationships.length
    : '—';
  const depCountDisplay = dependenciesState?.loadedForId === selectedSubject?.record_id
    ? (dependenciesState.graphUnavailable ? fallbackDeps.length : activeDepFacts.length || (dependenciesState.data?.relationships?.length ?? 0))
    : '—';
  const compCountDisplay = containmentState?.loadedForId === selectedSubject?.record_id
    ? componentItems.length
    : '—';
  const evCountDisplay = selectedSubject?.evidence_count ?? '—';

  const copyText = (text, setter) => {
    navigator.clipboard?.writeText(text).then(() => {
      setter(true);
      setTimeout(() => setter(false), 1800);
    }).catch(() => {});
  };

  return (
    <div className="intelligence-knowledge-panel" role="region" aria-label="Architecture Knowledge Explorer">
      {/* Explorer Header */}
      <div className="explorer-header-bar">
        <div className="explorer-header-left">
          <div className="explorer-header-icon" aria-hidden="true">◈</div>
          <div>
            <h3 className="explorer-title">Architecture Knowledge Explorer</h3>
            <p className="explorer-subtitle">
              Explore an entity&apos;s relationships, dependencies, components and supporting evidence.
            </p>
          </div>
        </div>
        <div className="explorer-header-actions">
          {cameFromSearch && onBackToSearch && (
            <button type="button" className="btn-explorer-secondary" onClick={onBackToSearch}>
              ← Back to Search
            </button>
          )}
          {selectedSubject && onAssembleContext && (
            <button
              type="button"
              className="btn-explorer-primary"
              disabled={contextLoading}
              onClick={() => onAssembleContext([
                { selector_type: 'record_id', record_kind: 'entity', record_id: selectedSubject.record_id },
              ])}
            >
              {contextLoading ? 'Assembling Bundle…' : 'Assemble Context Bundle'}
            </button>
          )}
          {graphUrl && (
            <a className="btn-explorer-secondary" href={graphUrl}>
              View in Graph
            </a>
          )}
        </div>
      </div>

      {/* Searchable Entity Selector */}
      <form className="explorer-search-form" onSubmit={handleCandidateSubmit}>
        <div className="explorer-search-row">
          <span className="explorer-search-icon" aria-hidden="true">⌕</span>
          <input
            type="text"
            value={candidateQuery}
            onChange={(e) => setCandidateQuery?.(e.target.value)}
            placeholder="Search an application, service, database, component, module... (e.g., fastapi, PostgreSQL, celery)"
            className="explorer-search-input"
            aria-label="Search architecture entity"
          />
          <button
            type="submit"
            className="btn-explorer-search"
            disabled={candidateLoading || !candidateQuery.trim()}
          >
            {candidateLoading ? 'Finding…' : 'Find Entity'}
          </button>
        </div>

        {/* Candidate Dropdown Results */}
        {candidateError && (
          <div className="knowledge-error-banner" role="alert">{candidateError}</div>
        )}
        {Array.isArray(candidateResults) && (
          <div className="explorer-candidates-box" role="region" aria-label="Entity candidates">
            {candidateResults.length === 0 ? (
              <p className="candidates-empty">No canonical entities matched &ldquo;{candidateQuery}&rdquo;.</p>
            ) : (
              <>
                <div className="candidates-header">
                  <span>Select an entity ({candidateResults.length} found)</span>
                </div>
                <div className="candidates-list">
                  {candidateResults.map((cand, idx) => {
                    const ns = formatNamespace(cand.namespace, cand.safe_metadata);
                    return (
                      <div key={cand.canonical_reference || cand.record_id || idx} className="candidate-row">
                        <div className="candidate-info">
                          <span className="candidate-name">{cand.name}</span>
                          {cand.kind && <span className="kind-badge">{formatLabel(cand.kind).toUpperCase()}</span>}
                          {cand.status && <span className={`status-badge status-${cand.status}`}>{formatLabel(cand.status)}</span>}
                          {ns && <span className="candidate-meta">Parent: {ns}</span>}
                          {cand.safe_metadata?.path && <code className="candidate-path">{cand.safe_metadata.path}</code>}
                        </div>
                        <button
                          type="button"
                          className="btn-select-candidate"
                          onClick={() => onSelectEntity?.({
                            record_id: cand.record_id,
                            logical_id: cand.canonical_reference,
                            name: cand.name,
                            selector_type: cand.record_id ? 'record_id' : 'logical_id',
                          })}
                        >
                          Explore →
                        </button>
                      </div>
                    );
                  })}
                </div>
              </>
            )}
          </div>
        )}
      </form>

      {/* Error Banners */}
      {knowledgeError && (
        <div className="knowledge-error-banner" role="alert">
          <strong>Knowledge Error:</strong> {knowledgeError}
        </div>
      )}
      {contextError && (
        <div className="knowledge-error-banner" role="alert">
          <strong>Context Bundle Error:</strong> {contextError}
        </div>
      )}

      {/* Ambiguity Resolution */}
      {Array.isArray(ambiguityCandidates) && ambiguityCandidates.length > 0 && (
        <div className="ambiguity-warning-card" role="region" aria-label="Multiple Candidates Found">
          <h4>Multiple Matching Elements Found</h4>
          <p className="ambiguity-desc">
            Select the exact canonical entity to investigate:
          </p>
          <div className="candidates-list">
            {ambiguityCandidates.map((cand) => (
              <div key={cand.record_id} className="candidate-row">
                <div className="candidate-info">
                  <span className="candidate-name">{cand.name || fallbackUriLabel(cand.logical_id)}</span>
                  {cand.kind && <span className="kind-badge">{formatLabel(cand.kind).toUpperCase()}</span>}
                </div>
                <button
                  type="button"
                  className="btn-select-candidate"
                  onClick={() => onSelectEntity?.({ record_id: cand.record_id, selector_type: 'record_id' })}
                >
                  Select Exact
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Resolving Loader */}
      {knowledgeLoading && (
        <div className="knowledge-loading-state" role="status">
          <span className="spinner-dot" />
          <span>Resolving canonical entity…</span>
        </div>
      )}

      {/* Initial Empty State */}
      {!knowledgeLoading && !selectedSubject && !ambiguityCandidates && (
        <div className="explorer-empty-hero">
          <p className="explorer-empty-title">Select an architectural entity to begin investigation</p>
          <p className="explorer-empty-desc">
            Search above by partial name, technology, or file path, or open any entity directly from Architecture Search.
          </p>
          <div className="search-example-chips">
            <span className="example-label">Quick find:</span>
            {['fastapi', 'PostgreSQL', 'celery', 'Auth Service'].map((q) => (
              <button
                key={q}
                type="button"
                className="example-chip"
                onClick={() => {
                  setCandidateQuery?.(q);
                  onSearchCandidates?.(q);
                }}
              >
                {q}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Selected Entity Investigation Workspace */}
      {!knowledgeLoading && selectedSubject && (
        <>
          {/* Selected Entity Overview Card */}
          <div className="subject-overview-card">
            <div className="subject-overview-main">
              <div className="subject-icon" aria-hidden="true">⬡</div>
              <div className="subject-identity">
                <div className="subject-title-row">
                  <h3 className="subject-name">{selectedSubject.name}</h3>
                  {selectedSubject.kind && (
                    <span className="kind-badge">{formatLabel(selectedSubject.kind).toUpperCase()}</span>
                  )}
                  {selectedSubject.status && (
                    <span className={`status-badge status-${selectedSubject.status}`}>
                      {formatLabel(selectedSubject.status)}
                    </span>
                  )}
                </div>
                <div className="subject-meta-row">
                  {deriveSubjectSubtitle(selectedSubject) && (
                    <span>{deriveSubjectSubtitle(selectedSubject)}</span>
                  )}
                  {extractPathFromSubject(selectedSubject) && (
                    <span>Source: <code>{extractPathFromSubject(selectedSubject)}</code></span>
                  )}
                  {formatNamespace(selectedSubject.namespace, selectedSubject.metadata) && (
                    <span>Boundary: {formatNamespace(selectedSubject.namespace, selectedSubject.metadata)}</span>
                  )}
                </div>
              </div>
            </div>

            <div className="subject-stats-grid">
              <div className="subject-stat-item">
                <span className="stat-label">Relationships:</span>
                <strong>{relCountDisplay}</strong>
              </div>
              <div className="subject-stat-item">
                <span className="stat-label">Dependencies:</span>
                <strong>{depCountDisplay}</strong>
              </div>
              <div className="subject-stat-item">
                <span className="stat-label">Components:</span>
                <strong>{compCountDisplay}</strong>
              </div>
              <div className="subject-stat-item">
                <span className="stat-label">Evidence:</span>
                <strong>{evCountDisplay}</strong>
              </div>
            </div>

            <div className="subject-card-actions">
              {architectureModelUrl && (
                <a className="btn-explorer-secondary" href={architectureModelUrl}>
                  Open Entity ↗
                </a>
              )}
              <button
                type="button"
                className="btn-explorer-secondary"
                onClick={() => setShowTechDetails((v) => !v)}
                aria-expanded={showTechDetails}
                title="Toggle technical canonical IDs"
              >
                {showTechDetails ? '▲' : '▼'}
              </button>
              {onClearSelection && (
                <button type="button" className="btn-explorer-secondary" onClick={onClearSelection}>
                  Change
                </button>
              )}
            </div>
          </div>

          {showTechDetails && (
            <div className="subject-tech-details">
              <div><strong>Record ID:</strong> <code>{selectedSubject.record_id}</code></div>
              <div><strong>Logical ID:</strong> <code>{selectedSubject.logical_id}</code></div>
              <button
                type="button"
                className="btn-explorer-secondary"
                onClick={() => copyText(selectedSubject.record_id, setCopiedId)}
              >
                {copiedId ? 'Copied!' : 'Copy Record ID'}
              </button>
            </div>
          )}

          {/* Inspectable ContextBundle Panel (placed at top so users see it immediately) */}
          {contextBundle && (
            <div className="context-bundle-card" role="region" aria-label="Assembled Context Bundle">
              <div className="bundle-header">
                <div>
                  <h4>Assembled Context Bundle</h4>
                  <p className="section-subtitle">
                    Structured C3 retrieval output ({contextBundle.outcome}) · Completeness: {contextBundle.coverage?.exhausted ? 'Complete' : 'Partial / Bounded'}
                  </p>
                </div>
                <div className="bundle-header-actions">
                  <button
                    type="button"
                    className="btn-explorer-secondary"
                    onClick={() => copyText(JSON.stringify(contextBundle, null, 2), setCopiedBundle)}
                  >
                    {copiedBundle ? 'Copied JSON!' : 'Copy JSON'}
                  </button>
                  <button
                    type="button"
                    className="btn-explorer-secondary"
                    onClick={() => setBundleMinimized((v) => !v)}
                    aria-expanded={!bundleMinimized}
                  >
                    {bundleMinimized ? 'Expand' : 'Minimize'}
                  </button>
                  {onCloseContext && (
                    <button
                      type="button"
                      className="btn-explorer-secondary"
                      onClick={onCloseContext}
                      aria-label="Close context bundle"
                    >
                      ×
                    </button>
                  )}
                </div>
              </div>

              {!bundleMinimized && (
                <>
                  <div className="explorer-tabs-bar" role="tablist" aria-label="Context Bundle Sections">
                    {[
                      { id: 'subjects', label: 'Subjects', count: contextBundle.resolved_subjects?.length ?? 0 },
                      { id: 'facts', label: 'Facts', count: contextBundle.facts?.length ?? 0 },
                      { id: 'relationships', label: 'Relationships', count: contextBundle.relationships?.length ?? 0 },
                      { id: 'evidence', label: 'Evidence', count: contextBundle.evidence?.length ?? 0 },
                      { id: 'unresolved', label: 'Unresolved', count: contextBundle.unresolved?.length ?? 0 },
                      { id: 'conflicts', label: 'Conflicts', count: contextBundle.conflicts?.length ?? 0 },
                      { id: 'coverage', label: 'Coverage & Omissions', count: contextBundle.omissions?.length ?? 0 },
                      { id: 'advanced', label: 'Limitations & Digest', count: null },
                    ].map((sec) => (
                      <button
                        key={sec.id}
                        type="button"
                        role="tab"
                        aria-selected={bundleSection === sec.id}
                        className={`explorer-tab ${bundleSection === sec.id ? 'active' : ''}`}
                        onClick={() => {
                          setBundleSection(sec.id);
                          setBundleShowAll(false);
                        }}
                      >
                        <span>{sec.label}</span>
                        {typeof sec.count === 'number' && <span className="tab-count-badge">{sec.count}</span>}
                      </button>
                    ))}
                  </div>

                  <div className="bundle-section-body">
                    {bundleSection === 'subjects' && (
                      <div className="rel-cards-stack">
                        {(contextBundle.resolved_subjects || []).map((s, i) => (
                          <div key={i} className="explorer-rel-card">
                            <div className="rel-card-info">
                              <div className="rel-card-title">{fallbackUriLabel(s.selected_logical_id)}</div>
                              <div className="rel-card-sub">{formatLabel(s.selected_kind)} · Resolution: {formatLabel(s.state)}</div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {bundleSection === 'facts' && (() => {
                      const items = contextBundle.facts || [];
                      const visible = bundleShowAll ? items : items.slice(0, 5);
                      return (
                        <div className="rel-cards-stack">
                          {visible.map((f) => (
                            <div key={f.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">{f.name} <span className="kind-badge">{formatLabel(f.kind).toUpperCase()}</span></div>
                                <div className="rel-card-sub">{f.evidence_count} evidence refs</div>
                              </div>
                              <span className={`status-badge status-${f.status}`}>{formatLabel(f.status)}</span>
                            </div>
                          ))}
                          {items.length > 5 && (
                            <button type="button" className="btn-explorer-secondary" onClick={() => setBundleShowAll((v) => !v)}>
                              {bundleShowAll ? 'Collapse list' : `Show all (${items.length})`}
                            </button>
                          )}
                        </div>
                      );
                    })()}

                    {bundleSection === 'relationships' && (() => {
                      const items = contextBundle.relationships || [];
                      const visible = bundleShowAll ? items : items.slice(0, 5);
                      return (
                        <div className="rel-cards-stack">
                          {visible.map((r) => (
                            <div key={r.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">
                                  {r.source_name || fallbackUriLabel(r.source_logical_id)} → {r.target_name || fallbackUriLabel(r.target_logical_id)}
                                </div>
                                <div className="rel-card-sub">{formatLabel(r.kind)} · {r.evidence_references?.length ?? 0} evidence refs</div>
                              </div>
                              <span className={`status-badge status-${r.status}`}>{formatLabel(r.status)}</span>
                            </div>
                          ))}
                          {items.length > 5 && (
                            <button type="button" className="btn-explorer-secondary" onClick={() => setBundleShowAll((v) => !v)}>
                              {bundleShowAll ? 'Collapse list' : `Show all (${items.length})`}
                            </button>
                          )}
                        </div>
                      );
                    })()}

                    {bundleSection === 'evidence' && (() => {
                      const items = contextBundle.evidence || [];
                      const visible = bundleShowAll ? items : items.slice(0, 5);
                      return (
                        <div className="rel-cards-stack">
                          {visible.map((ev) => (
                            <div key={ev.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title"><code>{ev.path}</code></div>
                                <div className="rel-card-sub">{formatLabel(ev.source_record_type)} · {formatLabel(ev.strength)} · {formatLabel(ev.polarity)}</div>
                              </div>
                            </div>
                          ))}
                          {items.length > 5 && (
                            <button type="button" className="btn-explorer-secondary" onClick={() => setBundleShowAll((v) => !v)}>
                              {bundleShowAll ? 'Collapse list' : `Show all (${items.length})`}
                            </button>
                          )}
                        </div>
                      );
                    })()}

                    {bundleSection === 'unresolved' && (
                      (contextBundle.unresolved || []).length === 0 ? (
                        <p className="rel-empty-col">No unresolved references in this bundle.</p>
                      ) : (
                        <div className="rel-cards-stack">
                          {contextBundle.unresolved.map((u) => (
                            <div key={u.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">{u.target_descriptor}</div>
                                <div className="rel-card-sub">Reason: {formatLabel(u.reason)} · Type: {formatLabel(u.unresolved_type)}</div>
                              </div>
                            </div>
                          ))}
                        </div>
                      )
                    )}

                    {bundleSection === 'conflicts' && (
                      (contextBundle.conflicts || []).length === 0 ? (
                        <p className="rel-empty-col">No conflicts in this bundle.</p>
                      ) : (
                        <div className="rel-cards-stack">
                          {contextBundle.conflicts.map((c) => (
                            <div key={c.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">{formatLabel(c.conflict_type)}</div>
                                <div className="rel-card-sub">Subject: {c.subject_key}</div>
                              </div>
                            </div>
                          ))}
                        </div>
                      )
                    )}

                    {bundleSection === 'coverage' && (
                      <div className="rel-inspector-grid">
                        <div><strong>Considered:</strong> {contextBundle.coverage?.considered_count ?? 0}</div>
                        <div><strong>Selected:</strong> {contextBundle.coverage?.selected_count ?? 0}</div>
                        <div><strong>Scanned:</strong> {contextBundle.coverage?.scanned_count ?? 0}</div>
                        <div><strong>Truncated:</strong> {contextBundle.coverage?.truncated ? 'Yes' : 'No'}</div>
                        {(contextBundle.omissions || []).map((o, idx) => (
                          <div key={idx}><strong>Omission ({o.source}):</strong> {formatLabel(o.reason)} ({o.omitted_count})</div>
                        ))}
                      </div>
                    )}

                    {bundleSection === 'advanced' && (
                      <div className="rel-inspector-grid">
                        <div><strong>C3 Semantic Digest:</strong> <code>{contextBundle.semantic_digest}</code></div>
                        <div><strong>Contract Version:</strong> <code>{contextBundle.c3_version}</code></div>
                        <div><strong>Architecture Version:</strong> <code>{contextBundle.scope?.architecture_version_id}</code></div>
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          )}

          {/* 4 Investigation Tabs */}
          <div className="explorer-tabs-bar" role="tablist" aria-label="Knowledge Investigation Sections">
            {[
              { id: 'relationships', label: 'Relationships', count: relationshipsState?.loadedForId === selectedSubject.record_id ? allRelationships.length : null },
              { id: 'dependencies', label: 'Dependencies', count: dependenciesState?.loadedForId === selectedSubject.record_id ? (dependenciesState.graphUnavailable ? fallbackDeps.length : activeDepFacts.length) : null },
              { id: 'components', label: 'Components', count: containmentState?.loadedForId === selectedSubject.record_id ? componentItems.length : null },
              { id: 'evidence', label: 'Evidence', count: selectedSubject.evidence_count },
            ].map((tab) => {
              const active = knowledgeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`explorer-tab ${active ? 'active' : ''}`}
                  onClick={() => onTabChange?.(tab.id)}
                >
                  <span>{tab.label}</span>
                  {typeof tab.count === 'number' && (
                    <span className="tab-count-badge">{tab.count}</span>
                  )}
                </button>
              );
            })}
          </div>

          {/* Tab 1: Relationships */}
          {knowledgeTab === 'relationships' && (
            <div className="explorer-section-panel" role="tabpanel" aria-label="Relationships">
              <div className="section-header-row">
                <div>
                  <h4>Relationships</h4>
                  <p className="section-subtitle">Direct architectural relationships for the selected entity, grouped by direction.</p>
                </div>
                <div className="section-filters">
                  <select
                    className="search-filter-select"
                    aria-label="Relationship kind"
                    value={relKindFilter}
                    onChange={(e) => {
                      setRelKindFilter(e.target.value);
                      setRelOutPage(0);
                      setRelInPage(0);
                    }}
                  >
                    <option value="">Relationship kind: All kinds</option>
                    {availableRelKinds.map((k) => (
                      <option key={k} value={k}>{formatLabel(k)}</option>
                    ))}
                  </select>
                  <select
                    className="search-filter-select"
                    aria-label="Relationship status"
                    value={relStatusFilter}
                    onChange={(e) => {
                      setRelStatusFilter(e.target.value);
                      setRelOutPage(0);
                      setRelInPage(0);
                    }}
                  >
                    <option value="">Status: All statuses</option>
                    {['confirmed', 'supported', 'inferred', 'unresolved', 'conflicting'].map((s) => (
                      <option key={s} value={s}>{formatLabel(s)}</option>
                    ))}
                  </select>
                </div>
              </div>

              {inspectedRel && (
                <div className="rel-inspector-box" role="region" aria-label="Relationship Inspector">
                  <div className="rel-inspector-header">
                    <h5>Relationship Details ({inspectedRel.direction})</h5>
                    <button type="button" className="btn-explorer-secondary" onClick={() => setInspectedRel(null)}>Close</button>
                  </div>
                  <div className="rel-inspector-grid">
                    <div><strong>Source:</strong> {inspectedRel.rel.source_name || fallbackUriLabel(inspectedRel.rel.source_logical_id)}</div>
                    <div><strong>Target:</strong> {inspectedRel.rel.target_name || fallbackUriLabel(inspectedRel.rel.target_logical_id)}</div>
                    <div><strong>Kind:</strong> {formatLabel(inspectedRel.rel.kind)} (<code>{inspectedRel.rel.kind}</code>)</div>
                    <div><strong>Status:</strong> {formatLabel(inspectedRel.rel.status)}</div>
                    <div><strong>Evidence References:</strong> {inspectedRel.rel.evidence_references?.length ?? 0}</div>
                  </div>
                  {onOpenEvidence && inspectedRel.rel.record_id && (
                    <button
                      type="button"
                      className="btn-explorer-primary"
                      onClick={() => onOpenEvidence({
                        relationship_id: inspectedRel.rel.record_id,
                        name: `${inspectedRel.rel.source_name || fallbackUriLabel(inspectedRel.rel.source_logical_id)} → ${inspectedRel.rel.target_name || fallbackUriLabel(inspectedRel.rel.target_logical_id)}`,
                      })}
                    >
                      Inspect Relationship Evidence
                    </button>
                  )}
                </div>
              )}

              {relationshipsState.loading && (
                <div className="knowledge-loading-state" role="status"><span className="spinner-dot" /> Loading relationships…</div>
              )}
              {relationshipsState.error && (
                <div className="knowledge-error-banner" role="alert">{relationshipsState.error}</div>
              )}
              {!relationshipsState.loading && !relationshipsState.error && filteredRelationships.length === 0 && (
                <div className="explorer-empty-section">No direct canonical relationships match the active filters.</div>
              )}
              {!relationshipsState.loading && filteredRelationships.length > 0 && (() => {
                const outTotalPages = Math.max(1, Math.ceil(outgoingRels.length / PAGE_SIZE));
                const safeOutPage = Math.min(relOutPage, outTotalPages - 1);
                const visibleOut = outgoingRels.slice(safeOutPage * PAGE_SIZE, (safeOutPage + 1) * PAGE_SIZE);
                const inTotalPages = Math.max(1, Math.ceil(incomingRels.length / PAGE_SIZE));
                const safeInPage = Math.min(relInPage, inTotalPages - 1);
                const visibleIn = incomingRels.slice(safeInPage * PAGE_SIZE, (safeInPage + 1) * PAGE_SIZE);
                return (
                <div className="relationships-columns">
                  <div className="rel-direction-col">
                    <h5 className="rel-col-heading">→ Outgoing ({outgoingRels.length})</h5>
                    {outgoingRels.length === 0 ? (
                      <p className="rel-empty-col">No outgoing relationships.</p>
                    ) : (
                      <>
                        <div className="rel-cards-stack">
                          {visibleOut.map((rel) => {
                            const src = rel.source_name || fallbackUriLabel(rel.source_logical_id);
                            const tgt = rel.target_name || fallbackUriLabel(rel.target_logical_id);
                            return (
                              <div key={rel.record_id} className="explorer-rel-card">
                                <div className="rel-card-info">
                                  <div className="rel-card-title">{src} → {tgt}</div>
                                  <div className="rel-card-sub">
                                    <span>{formatLabel(rel.kind)}</span>
                                    <span> · {rel.evidence_references?.length ?? 0} evidence refs</span>
                                  </div>
                                </div>
                                <div className="rel-card-actions">
                                  <span className={`status-badge status-${rel.status}`}>{formatLabel(rel.status)}</span>
                                  <button type="button" className="btn-card-primary" onClick={() => setInspectedRel({ rel, direction: 'Outgoing' })}>
                                    Inspect ↗
                                  </button>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                        {outgoingRels.length > PAGE_SIZE && (
                          <div className="search-pagination-row">
                            <span>Page {safeOutPage + 1} of {outTotalPages}</span>
                            <div className="pagination-buttons">
                              <button type="button" className="btn-pagination" disabled={safeOutPage === 0} onClick={() => setRelOutPage((p) => Math.max(0, p - 1))}>← Previous</button>
                              <button type="button" className="btn-pagination" disabled={safeOutPage + 1 >= outTotalPages} onClick={() => setRelOutPage((p) => p + 1)}>Next →</button>
                            </div>
                          </div>
                        )}
                      </>
                    )}
                  </div>

                  <div className="rel-direction-col">
                    <h5 className="rel-col-heading">← Incoming ({incomingRels.length})</h5>
                    {incomingRels.length === 0 ? (
                      <p className="rel-empty-col">No incoming relationships.</p>
                    ) : (
                      <>
                        <div className="rel-cards-stack">
                          {visibleIn.map((rel) => {
                            const src = rel.source_name || fallbackUriLabel(rel.source_logical_id);
                            const tgt = rel.target_name || fallbackUriLabel(rel.target_logical_id);
                            return (
                              <div key={rel.record_id} className="explorer-rel-card">
                                <div className="rel-card-info">
                                  <div className="rel-card-title">{src} → {tgt}</div>
                                  <div className="rel-card-sub">
                                    <span>{formatLabel(rel.kind)}</span>
                                    <span> · {rel.evidence_references?.length ?? 0} evidence refs</span>
                                  </div>
                                </div>
                                <div className="rel-card-actions">
                                  <span className={`status-badge status-${rel.status}`}>{formatLabel(rel.status)}</span>
                                  <button type="button" className="btn-card-primary" onClick={() => setInspectedRel({ rel, direction: 'Incoming' })}>
                                    Inspect ↗
                                  </button>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                        {incomingRels.length > PAGE_SIZE && (
                          <div className="search-pagination-row">
                            <span>Page {safeInPage + 1} of {inTotalPages}</span>
                            <div className="pagination-buttons">
                              <button type="button" className="btn-pagination" disabled={safeInPage === 0} onClick={() => setRelInPage((p) => Math.max(0, p - 1))}>← Previous</button>
                              <button type="button" className="btn-pagination" disabled={safeInPage + 1 >= inTotalPages} onClick={() => setRelInPage((p) => p + 1)}>Next →</button>
                            </div>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>
                );
              })()}
            </div>
          )}

          {/* Tab 2: Dependencies & Dependents */}
          {knowledgeTab === 'dependencies' && (
            <div className="explorer-section-panel" role="tabpanel" aria-label="Dependencies">
              <div className="section-header-row">
                <div>
                  <h4>Dependencies &amp; Dependents (1-hop bounded)</h4>
                  <p className="section-subtitle">
                    Excludes containment (`contains`) relationships. Shows direct 1-hop dependencies, not a complete transitive tree.
                  </p>
                </div>
                <div className="subtab-toggle">
                  <button
                    type="button"
                    className={`subtab-btn ${depSubTab === 'dependencies' ? 'active' : ''}`}
                    onClick={() => { setDepSubTab('dependencies'); setDepPage(0); }}
                  >
                    Dependencies ({dependenciesState.graphUnavailable ? fallbackDeps.length : (dependenciesState?.data?.facts?.filter((f) => f.logical_id !== selectedSubject.logical_id).length ?? 0)})
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${depSubTab === 'dependents' ? 'active' : ''}`}
                    onClick={() => { setDepSubTab('dependents'); setDepPage(0); }}
                  >
                    Dependents ({dependentsState.graphUnavailable ? fallbackDependents.length : (dependentsState?.data?.facts?.filter((f) => f.logical_id !== selectedSubject.logical_id).length ?? 0)})
                  </button>
                </div>
              </div>

              {activeDepState.graphUnavailable && (
                <div className="capability-notice-banner" role="status">
                  Graph projection (Neo4j) is currently unavailable — showing direct canonical dependency relationships instead.
                </div>
              )}
              {activeDepState.loading && (
                <div className="knowledge-loading-state" role="status"><span className="spinner-dot" /> Loading {depSubTab}…</div>
              )}
              {activeDepState.error && (
                <div className="knowledge-error-banner" role="alert">{activeDepState.error}</div>
              )}

              {!activeDepState.loading && !activeDepState.error && (
                <>
                  {activeDepState.graphUnavailable ? (
                    (depSubTab === 'dependencies' ? fallbackDeps : fallbackDependents).length === 0 ? (
                      <div className="explorer-empty-section">No direct canonical {depSubTab} found.</div>
                    ) : (
                      <div className="rel-cards-stack">
                        {(depSubTab === 'dependencies' ? fallbackDeps : fallbackDependents).map((rel) => {
                          const targetUri = depSubTab === 'dependencies' ? rel.target_logical_id : rel.source_logical_id;
                          const targetName = depSubTab === 'dependencies'
                            ? (rel.target_name || fallbackUriLabel(rel.target_logical_id))
                            : (rel.source_name || fallbackUriLabel(rel.source_logical_id));
                          const targetKind = depSubTab === 'dependencies' ? rel.target_kind : rel.source_kind;
                          return (
                            <div key={rel.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">
                                  {targetName} {targetKind && <span className="kind-badge">{formatLabel(targetKind).toUpperCase()}</span>}
                                </div>
                                <div className="rel-card-sub">
                                  {formatLabel(rel.kind)} · {depSubTab === 'dependencies' ? 'Outgoing' : 'Incoming'} · {rel.evidence_references?.length ?? 0} evidence refs
                                </div>
                              </div>
                              <div className="rel-card-actions">
                                <span className={`status-badge status-${rel.status}`}>{formatLabel(rel.status)}</span>
                                <button
                                  type="button"
                                  className="btn-card-primary"
                                  onClick={() => onSelectEntity?.({ logical_id: targetUri, selector_type: 'logical_id' })}
                                >
                                  Explore Entity →
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )
                  ) : activeDepFacts.length === 0 ? (
                    <div className="explorer-empty-section">No {depSubTab} recorded for this entity.</div>
                  ) : (() => {
                    const depTotalPages = Math.max(1, Math.ceil(activeDepFacts.length / PAGE_SIZE));
                    const safeDepPage = Math.min(depPage, depTotalPages - 1);
                    const visibleDeps = activeDepFacts.slice(safeDepPage * PAGE_SIZE, (safeDepPage + 1) * PAGE_SIZE);
                    return (
                    <>
                      <div className="rel-cards-stack">
                        {visibleDeps.map((fact) => {
                          const matchingRel = activeDepRels.find(
                            (r) => r.target_logical_id === fact.logical_id || r.source_logical_id === fact.logical_id
                          );
                          return (
                            <div key={fact.record_id} className="explorer-rel-card">
                              <div className="rel-card-info">
                                <div className="rel-card-title">
                                  {fact.name} <span className="kind-badge">{formatLabel(fact.kind).toUpperCase()}</span>
                                </div>
                                <div className="rel-card-sub">
                                  {matchingRel ? `${formatLabel(matchingRel.kind)} · ` : ''}{fact.evidence_count} evidence refs
                                </div>
                              </div>
                              <div className="rel-card-actions">
                                <span className={`status-badge status-${fact.status}`}>{formatLabel(fact.status)}</span>
                                {onQueryPaths && (
                                  <button
                                    type="button"
                                    className="btn-card-secondary"
                                    onClick={() => onQueryPaths(fact.record_id)}
                                  >
                                    Paths
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="btn-card-primary"
                                  onClick={() => onSelectEntity?.({ record_id: fact.record_id, selector_type: 'record_id' })}
                                >
                                  Explore Entity →
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                      {activeDepFacts.length > PAGE_SIZE && (
                        <div className="search-pagination-row">
                          <span>Page {safeDepPage + 1} of {depTotalPages}</span>
                          <div className="pagination-buttons">
                            <button type="button" className="btn-pagination" disabled={safeDepPage === 0} onClick={() => setDepPage((p) => Math.max(0, p - 1))}>← Previous</button>
                            <button type="button" className="btn-pagination" disabled={safeDepPage + 1 >= depTotalPages} onClick={() => setDepPage((p) => p + 1)}>Next →</button>
                          </div>
                        </div>
                      )}
                    </>
                    );
                  })()}
                </>
              )}

              {pathsState.loading && (
                <div className="knowledge-loading-state" role="status"><span className="spinner-dot" /> Computing bounded paths…</div>
              )}
              {pathsState.error && (
                <div className="knowledge-error-banner" role="alert">{pathsState.error}</div>
              )}
              {pathsState.data?.paths && (
                <div className="rel-inspector-box">
                  <h5>Bounded Paths (max depth 3): {pathsState.data.paths.length} found</h5>
                  {pathsState.data.paths.map((p, i) => (
                    <div key={i} className="path-row">
                      Path {i + 1}: {(p.node_ids || []).length} nodes, {(p.edge_ids || []).length} edges
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Tab 3: Components (Containment) */}
          {knowledgeTab === 'components' && (
            <div className="explorer-section-panel" role="tabpanel" aria-label="Components">
              <div className="section-header-row">
                <div>
                  <h4>Contained Components (Direct Children)</h4>
                  <p className="section-subtitle">Derived strictly from canonical `contains` relationships.</p>
                </div>
                {availableCompKinds.length > 0 && (
                  <select
                    className="search-filter-select"
                    aria-label="Component kind"
                    value={compKindFilter}
                    onChange={(e) => {
                      setCompKindFilter(e.target.value);
                      setCompPage(0);
                    }}
                  >
                    <option value="">All kinds ({componentItems.length})</option>
                    {availableCompKinds.map((k) => (
                      <option key={k} value={k}>{formatLabel(k)}</option>
                    ))}
                  </select>
                )}
              </div>

              {containmentState.graphUnavailable && (
                <div className="capability-notice-banner" role="status">
                  Graph projection is unavailable — showing direct canonical `contains` relationships.
                </div>
              )}
              {containmentState.loading && (
                <div className="knowledge-loading-state" role="status"><span className="spinner-dot" /> Loading contained components…</div>
              )}
              {containmentState.error && (
                <div className="knowledge-error-banner" role="alert">{containmentState.error}</div>
              )}
              {!containmentState.loading && !containmentState.error && filteredComponents.length === 0 && (
                <div className="explorer-empty-section">
                  This {formatLabel(selectedSubject.kind).toLowerCase() || 'entity'} does not contain child components. Check <strong>Relationships</strong> or <strong>Dependencies</strong> to see what connects to it.
                </div>
              )}
              {!containmentState.loading && filteredComponents.length > 0 && (() => {
                const compTotalPages = Math.max(1, Math.ceil(filteredComponents.length / PAGE_SIZE));
                const safeCompPage = Math.min(compPage, compTotalPages - 1);
                const visibleComps = filteredComponents.slice(safeCompPage * PAGE_SIZE, (safeCompPage + 1) * PAGE_SIZE);
                return (
                <>
                  <div className="rel-cards-stack">
                    {visibleComps.map((comp, idx) => (
                      <div key={comp.record_id || comp.logical_id || idx} className="explorer-rel-card">
                        <div className="rel-card-info">
                          <div className="rel-card-title">
                            {comp.name} {comp.kind && <span className="kind-badge">{formatLabel(comp.kind).toUpperCase()}</span>}
                          </div>
                          <div className="rel-card-sub">
                            {comp.evidence_count ?? 0} evidence refs
                          </div>
                        </div>
                        <div className="rel-card-actions">
                          {comp.status && <span className={`status-badge status-${comp.status}`}>{formatLabel(comp.status)}</span>}
                          <button
                            type="button"
                            className="btn-card-primary"
                            onClick={() => onSelectEntity?.({
                              record_id: comp.record_id,
                              logical_id: comp.logical_id,
                              selector_type: comp.record_id ? 'record_id' : 'logical_id',
                            })}
                          >
                            Open as Subject →
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                  {filteredComponents.length > PAGE_SIZE && (
                    <div className="search-pagination-row">
                      <span>Page {safeCompPage + 1} of {compTotalPages}</span>
                      <div className="pagination-buttons">
                        <button type="button" className="btn-pagination" disabled={safeCompPage === 0} onClick={() => setCompPage((p) => Math.max(0, p - 1))}>← Previous</button>
                        <button type="button" className="btn-pagination" disabled={safeCompPage + 1 >= compTotalPages} onClick={() => setCompPage((p) => p + 1)}>Next →</button>
                      </div>
                    </div>
                  )}
                </>
                );
              })()}
            </div>
          )}

          {/* Tab 4: Evidence */}
          {knowledgeTab === 'evidence' && (
            <div className="explorer-section-panel" role="tabpanel" aria-label="Evidence">
              <div className="section-header-row">
                <div>
                  <h4>Canonical Evidence</h4>
                  <p className="section-subtitle">Metadata-first provenance records supporting or opposing this entity.</p>
                </div>
                <div className="section-filters">
                  <select
                    className="search-filter-select"
                    aria-label="Evidence polarity"
                    value={evPolarityFilter}
                    onChange={(e) => setEvPolarityFilter(e.target.value)}
                  >
                    <option value="">Polarity: All</option>
                    <option value="supporting">Supporting</option>
                    <option value="opposing">Opposing / Conflicting</option>
                  </select>
                  <select
                    className="search-filter-select"
                    aria-label="Evidence strength"
                    value={evStrengthFilter}
                    onChange={(e) => setEvStrengthFilter(e.target.value)}
                  >
                    <option value="">Strength: All</option>
                    {availableStrengths.map((s) => (
                      <option key={s} value={s}>{formatLabel(s)}</option>
                    ))}
                  </select>
                </div>
              </div>

              {entityEvidenceState.loading && (
                <div className="knowledge-loading-state" role="status"><span className="spinner-dot" /> Loading evidence…</div>
              )}
              {entityEvidenceState.error && (
                <div className="knowledge-error-banner" role="alert">{entityEvidenceState.error}</div>
              )}
              {!entityEvidenceState.loading && !entityEvidenceState.error && filteredEvidence.length === 0 && (
                <div className="explorer-empty-section">No evidence records match the selected filters.</div>
              )}
              {!entityEvidenceState.loading && filteredEvidence.length > 0 && (
                <>
                  <div className="rel-cards-stack">
                    {filteredEvidence.map((ev, idx) => {
                      const startLine = ev.range_data?.start_line;
                      const endLine = ev.range_data?.end_line;
                      return (
                        <div key={ev.record_id || idx} className={`explorer-rel-card ${ev.polarity === 'opposing' ? 'opposing-evidence' : ''}`}>
                          <div className="rel-card-info">
                            <div className="rel-card-title">
                              <code>{ev.path || ev.logical_id}</code>
                              <span className="kind-badge">{formatLabel(ev.source_record_type).toUpperCase()}</span>
                            </div>
                            <div className="rel-card-sub">
                              {startLine && <span>Lines {startLine}{endLine && endLine !== startLine ? `–${endLine}` : ''} · </span>}
                              {ev.producer_id && <span>Producer: {ev.producer_id} · </span>}
                              <span>Strength: {formatLabel(ev.strength)}</span>
                            </div>
                          </div>
                          <div className="rel-card-actions">
                            <span className={`status-badge status-${ev.polarity === 'opposing' ? 'conflicting' : 'confirmed'}`}>
                              {formatLabel(ev.polarity)}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  <div className="search-pagination-row">
                    <span>Page {entityEvidenceState.cursorIndex + 1}</span>
                    <div className="pagination-buttons">
                      <button
                        type="button"
                        className="btn-pagination"
                        disabled={entityEvidenceState.cursorIndex === 0 || entityEvidenceState.loading}
                        onClick={() => onLoadTab?.('evidence', selectedSubject, {
                          cursor: entityEvidenceState.cursorStack[entityEvidenceState.cursorIndex - 1],
                          cursorIndex: entityEvidenceState.cursorIndex - 1,
                        })}
                      >
                        ← Previous
                      </button>
                      <button
                        type="button"
                        className="btn-pagination"
                        disabled={!entityEvidenceState.page?.next_cursor || entityEvidenceState.loading}
                        onClick={() => onLoadTab?.('evidence', selectedSubject, {
                          cursor: entityEvidenceState.page.next_cursor,
                          cursorIndex: entityEvidenceState.cursorIndex + 1,
                        })}
                      >
                        Next →
                      </button>
                    </div>
                  </div>
                </>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export default KnowledgePanel;
