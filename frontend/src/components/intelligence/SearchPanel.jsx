import React, { useState, useEffect } from 'react';

const ENTITY_KIND_OPTIONS = [
  { value: 'application', label: 'Applications' },
  { value: 'frontend_application', label: 'Frontend Applications' },
  { value: 'service', label: 'Services' },
  { value: 'component', label: 'Components' },
  { value: 'module', label: 'Modules' },
  { value: 'controller', label: 'Controllers' },
  { value: 'worker', label: 'Workers' },
  { value: 'data_repository', label: 'Data Repositories' },
  { value: 'database', label: 'Databases' },
  { value: 'endpoint', label: 'Endpoints' },
  { value: 'queue', label: 'Queues' },
  { value: 'message_broker', label: 'Message Brokers' },
  { value: 'topic', label: 'Topics' },
  { value: 'external_service', label: 'External Services' },
  { value: 'external_api', label: 'External APIs' },
  { value: 'library', label: 'Libraries' },
  { value: 'configuration_component', label: 'Configuration' },
];

const STATUS_OPTIONS = [
  { value: 'confirmed', label: 'Confirmed' },
  { value: 'supported', label: 'Supported' },
  { value: 'inferred', label: 'Inferred' },
  { value: 'unresolved', label: 'Unresolved' },
  { value: 'conflicting', label: 'Conflicting' },
];

const EXAMPLE_QUERIES = ['fastapi', 'PostgreSQL', 'database', 'queue', 'authentication'];
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f-]{27}$/i;

function formatLabel(raw) {
  if (!raw || typeof raw !== 'string') return '';
  return raw.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatNamespace(ns, safeMeta) {
  const raw = safeMeta?.application_namespace || ns;
  if (!raw || typeof raw !== 'string') return null;
  const cleaned = raw.replace(/^application\./, '').replace(/^root:/, '');
  if (!cleaned) return null;
  if (cleaned === 'fastapi') return 'FastAPI application';
  if (cleaned === 'express') return 'Express application';
  if (cleaned === 'react') return 'React application';
  if (cleaned === 'django') return 'Django application';
  return cleaned;
}

function extractSourcePath(item) {
  if (item.source_reference?.path) return item.source_reference.path;
  if (item.safe_metadata?.path) return item.safe_metadata.path;
  if (typeof item.canonical_reference === 'string' && item.canonical_reference.startsWith('architecture://')) {
    const tail = decodeURIComponent(item.canonical_reference.split('/').pop() || '').split('~')[0];
    if (tail.includes('/') || /\.[a-z0-9]{1,6}$/i.test(tail)) {
      return tail;
    }
  }
  return null;
}

function deriveEntitySubtitle(item) {
  const meta = item.safe_metadata || {};
  const parts = [];
  if (meta.framework) parts.push(formatLabel(meta.framework));
  if (meta.database_engine) parts.push(formatLabel(meta.database_engine));
  if (meta.infrastructure_kind && !parts.length) parts.push(formatLabel(meta.infrastructure_kind));
  if (meta.architectural_role) parts.push(formatLabel(meta.architectural_role));
  if (meta.runtime_role && meta.runtime_role !== meta.architectural_role) {
    parts.push(formatLabel(meta.runtime_role));
  }
  if (parts.length === 0) return null;
  return parts.join(' · ');
}

function fallbackUriLabel(uri) {
  if (!uri || typeof uri !== 'string') return 'Unknown';
  if (!uri.includes('://')) return uri;
  const tail = decodeURIComponent(uri.split('/').pop() || '').split('~')[0];
  return tail.split('/').pop() || uri;
}

function getEntityGlyph(kind) {
  switch (kind) {
    case 'database':
      return '⛁';
    case 'application':
    case 'frontend_application':
      return '⬢';
    case 'queue':
    case 'message_broker':
    case 'topic':
      return '⇄';
    case 'endpoint':
      return '⌖';
    case 'service':
    case 'controller':
    case 'worker':
      return '⚙';
    default:
      return '▦';
  }
}

export function SearchPanel({
  searchQuery,
  setSearchQuery,
  searchCategory = 'entity',
  onCategoryChange,
  searchSort = 'relevance',
  onSortChange,
  searchFilters,
  setSearchFilters,
  searchStatus,
  searchPage,
  searchLoading,
  searchError,
  searchCursorIndex = 0,
  hasMoreSearch = false,
  onSearch,
  onClearSearch,
  onNextPage,
  onPrevPage,
  onInspectSubject,
  onOpenEvidence,
}) {
  const [expandedEvidenceKey, setExpandedEvidenceKey] = useState(null);
  const [bannerDismissed, setBannerDismissed] = useState(false);

  const isSearchReady = Boolean(
    searchStatus?.is_readable &&
      searchStatus?.freshness !== 'BUILDING' &&
      searchStatus?.freshness !== 'FAILED' &&
      searchStatus?.freshness !== 'UNAVAILABLE'
  );

  // Re-show banner when readiness transitions from building/unavailable -> ready
  useEffect(() => {
    setBannerDismissed(false);
  }, [isSearchReady, searchStatus?.freshness]);

  // Auto-dismiss status banner (ready or not-ready) after 3 seconds
  useEffect(() => {
    if (!searchStatus || bannerDismissed) return undefined;
    const timer = setTimeout(() => setBannerDismissed(true), 3000);
    return () => clearTimeout(timer);
  }, [searchStatus, isSearchReady, searchStatus?.freshness, bannerDismissed]);

  const handleQuerySubmit = (e) => {
    e.preventDefault();
    onSearch?.();
  };

  const selectedEntityKind = searchFilters?.entity_kinds?.[0] || '';
  const selectedStatus = searchFilters?.statuses?.[0] || '';
  const hasActiveFilters = Boolean(selectedEntityKind || selectedStatus);

  const handleEntityKindChange = (e) => {
    const val = e.target.value;
    setSearchFilters({
      ...searchFilters,
      entity_kinds: val ? [val] : [],
    });
  };

  const handleStatusChange = (e) => {
    const val = e.target.value;
    setSearchFilters({
      ...searchFilters,
      statuses: val ? [val] : [],
    });
  };

  const handleClearFilters = () => {
    setSearchFilters({
      ...searchFilters,
      entity_kinds: [],
      statuses: [],
    });
  };

  const counts = searchPage?.category_counts || null;
  const totalHits = searchPage?.total_hits ?? 0;
  const pageSize = 10;
  const rangeStart = totalHits === 0 ? 0 : searchCursorIndex * pageSize + 1;
  const rangeEnd = totalHits === 0 ? 0 : Math.min(totalHits, searchCursorIndex * pageSize + (searchPage?.items?.length || 0));

  const categoryPlural =
    searchCategory === 'relationship'
      ? totalHits === 1 ? 'relationship' : 'relationships'
      : searchCategory === 'evidence'
        ? 'evidence records'
        : totalHits === 1 ? 'entity' : 'entities';

  return (
    <div className="intelligence-search-panel" role="region" aria-label="Architecture Search">
      {/* Search Readiness Banner */}
      {searchStatus && !bannerDismissed && (
        <div
          className={`search-freshness-banner ${isSearchReady ? 'is-ready' : `freshness-${(searchStatus.freshness || 'unknown').toLowerCase()}`}`}
          role="status"
        >
          <span>
            {isSearchReady ? (
              <>Search Index is <strong>READY</strong></>
            ) : (
              <>
                Search Index is <strong>{searchStatus.freshness || searchStatus.resource_state}</strong>
                {!searchStatus.is_readable
                  ? ' — search is currently unavailable for this version.'
                  : ' — index is updating.'}
              </>
            )}
          </span>
          <button
            type="button"
            className="btn-banner-dismiss"
            onClick={() => setBannerDismissed(true)}
            aria-label="Dismiss status notice"
            title="Dismiss"
          >
            ×
          </button>
        </div>
      )}

      {/* Unified Search Input */}
      <form className="search-input-form" onSubmit={handleQuerySubmit}>
        <div className="search-input-row">
          <div className="search-input-wrapper">
            <span className="search-input-icon" aria-hidden="true">⌕</span>
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search applications, components, services, databases, APIs, relationships..."
              className="search-text-field"
              aria-label="Search query"
            />
            {searchQuery && (
              <button
                type="button"
                className="btn-search-clear"
                onClick={() => onClearSearch ? onClearSearch() : setSearchQuery('')}
                aria-label="Clear search"
                title="Clear search"
              >
                ×
              </button>
            )}
          </div>
          <button type="submit" className="btn-search-submit" disabled={searchLoading}>
            {searchLoading ? 'Searching…' : 'Search'}
          </button>
        </div>

        {/* Result Category Tabs */}
        <div className="search-category-tabs" role="tablist" aria-label="Search categories">
          {[
            { id: 'entity', label: 'Entities', icon: '◫' },
            { id: 'relationship', label: 'Relationships', icon: '⇄' },
            { id: 'evidence', label: 'Evidence', icon: '▤' },
          ].map((tab) => {
            const count = counts && typeof counts[tab.id] === 'number' ? counts[tab.id] : null;
            const active = searchCategory === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                className={`search-category-tab ${active ? 'active' : ''}`}
                onClick={() => onCategoryChange?.(tab.id)}
              >
                <span className="tab-icon" aria-hidden="true">{tab.icon}</span>
                <span>{tab.label}</span>
                {count !== null && (
                  <span className="tab-count-badge">{count.toLocaleString()}</span>
                )}
              </button>
            );
          })}
        </div>

        {/* Compact Filter Row */}
        <div className="search-filter-bar">
          <span className="filter-bar-label">Filter by:</span>
          {searchCategory === 'entity' && (
            <label className="filter-select-label">
              <span className="sr-only">Entity type</span>
              <select
                className="search-filter-select"
                aria-label="Entity type"
                value={selectedEntityKind}
                onChange={handleEntityKindChange}
              >
                <option value="">Entity type: All</option>
                {ENTITY_KIND_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </label>
          )}
          {searchCategory !== 'evidence' && (
            <label className="filter-select-label">
              <span className="sr-only">Evidence status</span>
              <select
                className="search-filter-select"
                aria-label="Evidence status"
                value={selectedStatus}
                onChange={handleStatusChange}
              >
                <option value="">Evidence status: All</option>
                {STATUS_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </label>
          )}
          {hasActiveFilters && (
            <button
              type="button"
              className="btn-clear-filters"
              onClick={handleClearFilters}
            >
              Clear filters
            </button>
          )}
        </div>
      </form>

      {/* Error Banner */}
      {searchError && (
        <div className="search-error-banner" role="alert">
          {searchError}
        </div>
      )}

      {/* Results Section */}
      <div className="search-results-container">
        {!searchLoading && !searchPage && !searchError && (
          <div className="search-initial-state">
            <p className="search-initial-title">Search across the selected Architecture Version</p>
            <p className="search-initial-subtitle">
              Find applications, services, databases, APIs, relationships, and source evidence by name, keyword, or file path.
            </p>
            <div className="search-example-chips">
              <span className="example-label">Try:</span>
              {EXAMPLE_QUERIES.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  className="example-chip"
                  onClick={() => {
                    setSearchQuery(ex);
                    onSearch?.({ q: ex });
                  }}
                >
                  {ex}
                </button>
              ))}
            </div>
          </div>
        )}

        {searchLoading && (
          <div className="search-loading-placeholder" role="status">
            <span className="spinner-dot" />
            <span>Searching architecture…</span>
          </div>
        )}

        {!searchLoading && searchPage && searchPage.items?.length === 0 && (
          <div className="search-empty-state">
            <p>No {categoryPlural} match “{searchQuery}”{hasActiveFilters ? ' with the active filters' : ''}.</p>
            {hasActiveFilters && (
              <button type="button" className="btn-clear-filters" onClick={handleClearFilters}>
                Clear filters
              </button>
            )}
          </div>
        )}

        {!searchLoading && searchPage && searchPage.items?.length > 0 && (
          <>
            <div className="search-results-summary-bar">
              <div className="search-results-count">
                <strong>{totalHits.toLocaleString()}</strong> {categoryPlural} found
                {typeof searchPage.took_ms === 'number' && (
                  <span className="search-took-ms"> · {searchPage.took_ms} ms</span>
                )}
              </div>
              <div className="search-sort-control">
                <select
                  className="search-filter-select"
                  aria-label="Sort results"
                  value={searchSort}
                  onChange={(e) => onSortChange?.(e.target.value)}
                >
                  <option value="relevance">Most relevant</option>
                  <option value="name_asc">Name (A–Z)</option>
                </select>
              </div>
            </div>

            <div className="search-cards-list">
              {searchPage.items.map((item) => {
                const uuidEvidence = (item.evidence_ids || []).filter((id) => UUID_RE.test(id));

                if (item.document_kind === 'relationship') {
                  const srcLabel = item.source_title || fallbackUriLabel(item.source_logical_id);
                  const tgtLabel = item.target_title || fallbackUriLabel(item.target_logical_id);
                  const relTitle = `${srcLabel} → ${tgtLabel}`;
                  return (
                    <div key={item.knowledge_key} className="search-result-card">
                      <div className="search-card-icon" aria-hidden="true">⇄</div>
                      <div className="search-card-main">
                        <div className="search-card-title-row">
                          <h4 className="result-name">{relTitle}</h4>
                          {item.kind && (
                            <span className="kind-badge">{formatLabel(item.kind).toUpperCase()}</span>
                          )}
                        </div>
                        {(item.source_kind || item.target_kind) && (
                          <div className="result-subtitle">
                            {formatLabel(item.source_kind || 'component')} → {formatLabel(item.target_kind || 'component')}
                          </div>
                        )}
                      </div>
                      <div className="search-card-right">
                        {item.status && (
                          <span className={`status-badge status-${item.status}`}>{formatLabel(item.status)}</span>
                        )}
                        {uuidEvidence.length > 0 && onOpenEvidence && (
                          <button
                            type="button"
                            className="btn-card-secondary"
                            onClick={() => onOpenEvidence({
                              evidence_ids: uuidEvidence,
                              name: relTitle,
                            })}
                          >
                            Evidence
                          </button>
                        )}
                        {onInspectSubject && (
                          <button
                            type="button"
                            className="btn-card-primary"
                            onClick={() => onInspectSubject({
                              logical_id: item.canonical_reference,
                              record_kind: 'relationship',
                            })}
                          >
                            Inspect relationship →
                          </button>
                        )}
                      </div>
                    </div>
                  );
                }

                if (item.document_kind === 'evidence') {
                  const srcRef = item.source_reference || {};
                  const lineStart = srcRef.source_range?.start_line;
                  const lineEnd = srcRef.source_range?.end_line;
                  const isExpanded = expandedEvidenceKey === item.knowledge_key;
                  return (
                    <div key={item.knowledge_key} className="search-result-card search-result-card-stack">
                      <div className="search-result-card-top">
                        <div className="search-card-icon" aria-hidden="true">▤</div>
                        <div className="search-card-main">
                          <div className="search-card-title-row">
                            <h4 className="result-name">{srcRef.path || item.title}</h4>
                            {item.kind && (
                              <span className="kind-badge">{formatLabel(item.kind).toUpperCase()}</span>
                            )}
                          </div>
                          <div className="result-meta-line">
                            {lineStart && (
                              <span>Lines {lineStart}{lineEnd && lineEnd !== lineStart ? `–${lineEnd}` : ''}</span>
                            )}
                            {srcRef.producer_id && (
                              <span>{lineStart ? ' · ' : ''}Producer: {srcRef.producer_id}</span>
                            )}
                          </div>
                        </div>
                        <div className="search-card-right">
                          {item.status && (
                            <span className={`status-badge status-${item.status}`}>{formatLabel(item.status)}</span>
                          )}
                          <button
                            type="button"
                            className="btn-card-primary"
                            onClick={() => {
                              if (uuidEvidence.length > 0 && onOpenEvidence) {
                                onOpenEvidence({ evidence_ids: uuidEvidence, name: srcRef.path || item.title });
                              } else {
                                setExpandedEvidenceKey(isExpanded ? null : item.knowledge_key);
                              }
                            }}
                          >
                            {isExpanded ? 'Hide details' : 'Inspect evidence →'}
                          </button>
                        </div>
                      </div>
                      {isExpanded && (
                        <div className="search-evidence-details">
                          <div><strong>Path:</strong> <code>{srcRef.path || item.title}</code></div>
                          {lineStart && <div><strong>Range:</strong> Lines {lineStart}–{lineEnd || lineStart}</div>}
                          {srcRef.source_record_type && <div><strong>Type:</strong> {srcRef.source_record_type}</div>}
                          {srcRef.polarity && <div><strong>Polarity:</strong> {srcRef.polarity}</div>}
                          {srcRef.strength && <div><strong>Strength:</strong> {srcRef.strength}</div>}
                        </div>
                      )}
                    </div>
                  );
                }

                // Default: Entity result card
                const sourcePath = extractSourcePath(item);
                const parentLabel = formatNamespace(item.namespace, item.safe_metadata);
                const subtitle = deriveEntitySubtitle(item);
                return (
                  <div key={item.knowledge_key} className="search-result-card">
                    <div className="search-card-icon" aria-hidden="true">
                      {getEntityGlyph(item.kind)}
                    </div>
                    <div className="search-card-main">
                      <div className="search-card-title-row">
                        <h4 className="result-name">{item.title}</h4>
                        {item.kind && (
                          <span className="kind-badge">{formatLabel(item.kind).toUpperCase()}</span>
                        )}
                      </div>
                      {subtitle && <div className="result-subtitle">{subtitle}</div>}
                      {(sourcePath || parentLabel) && (
                        <div className="result-meta-line">
                          {sourcePath && <code className="result-path">{sourcePath}</code>}
                          {sourcePath && parentLabel && <span className="meta-dot"> · </span>}
                          {parentLabel && <span>Parent: {parentLabel}</span>}
                        </div>
                      )}
                    </div>
                    <div className="search-card-right">
                      {item.status && (
                        <span className={`status-badge status-${item.status}`}>{formatLabel(item.status)}</span>
                      )}
                      {uuidEvidence.length > 0 && onOpenEvidence && (
                        <button
                          type="button"
                          className="btn-card-secondary"
                          onClick={() => onOpenEvidence({
                            evidence_ids: uuidEvidence,
                            name: item.title,
                          })}
                        >
                          Evidence
                        </button>
                      )}
                      {onInspectSubject && (
                        <button
                          type="button"
                          className="btn-card-primary"
                          onClick={() => onInspectSubject({
                            logical_id: item.canonical_reference,
                            record_kind: 'entity',
                          })}
                        >
                          Open entity →
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Pagination Controls */}
            <div className="search-pagination-row">
              <span className="pagination-range-label">
                Showing {rangeStart}–{rangeEnd} of {totalHits.toLocaleString()}
              </span>
              <div className="pagination-buttons">
                <button
                  type="button"
                  className="btn-pagination"
                  disabled={searchCursorIndex === 0 || searchLoading}
                  onClick={onPrevPage}
                >
                  ← Previous
                </button>
                <span className="pagination-current-label">
                  Page {searchCursorIndex + 1}
                </span>
                <button
                  type="button"
                  className="btn-pagination"
                  disabled={!hasMoreSearch || searchLoading}
                  onClick={onNextPage}
                >
                  Next →
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

export default SearchPanel;
