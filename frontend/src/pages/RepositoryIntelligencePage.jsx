import React, { useState, useEffect } from 'react';
import { useRepositoryIntelligence } from '../hooks/useRepositoryIntelligence.js';
import { useProjectRole } from '../hooks/useProjectRole.js';
import { useIntelligenceDelivery } from '../hooks/useIntelligenceDelivery.js';
import { useIntelligenceQuery } from '../hooks/useIntelligenceQuery.js';
import { IntelligenceHeader } from '../components/intelligence/IntelligenceHeader.jsx';
import { IntelligenceErrorBoundary } from '../components/intelligence/IntelligenceErrorBoundary.jsx';
import { DeliveryStatus } from '../components/intelligence/DeliveryStatus.jsx';
import { DiagramPanel } from '../components/intelligence/DiagramPanel.jsx';
import { SearchPanel } from '../components/intelligence/SearchPanel.jsx';
import { KnowledgePanel } from '../components/intelligence/KnowledgePanel.jsx';
import { EvidencePanel } from '../components/intelligence/EvidencePanel.jsx';
import { ReportPanel } from '../components/intelligence/ReportPanel.jsx';
import '../styles/intelligence.css';

/**
 * Repository Intelligence Page (M6 Unified Workspace)
 *
 * Provides a unified intelligence workspace spanning Diagrams, Search, Knowledge, and Reports
 * with a shared bounded evidence drawer and compact delivery strip.
 */
export default function RepositoryIntelligencePage({
  projectId,
  repositoryId,
  analysisId,
  versionId,
}) {
  const getTabFromLocation = () => {
    const hash = window.location.hash || '';
    const qIndex = hash.indexOf('?');
    if (qIndex !== -1) {
      const sp = new URLSearchParams(hash.slice(qIndex));
      const t = sp.get('tab');
      if (['diagrams', 'search', 'knowledge', 'reports'].includes(t)) return t;
    }
    const sp = new URLSearchParams(window.location.search);
    const t = sp.get('tab');
    if (['diagrams', 'search', 'knowledge', 'reports'].includes(t)) return t;
    return 'diagrams';
  };

  const [activeTab, setActiveTab] = useState(getTabFromLocation);
  const [cameFromSearch, setCameFromSearch] = useState(false);

  const getHashSearchParams = () => {
    const hash = window.location.hash || '';
    const qIndex = hash.indexOf('?');
    return qIndex !== -1 ? new URLSearchParams(hash.slice(qIndex)) : new URLSearchParams();
  };

  useEffect(() => {
    const onHashChange = () => {
      setActiveTab(getTabFromLocation());
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const handleTabChange = (tab, extraParams = {}) => {
    setActiveTab(tab);
    const hash = window.location.hash || '';
    const baseHash = hash.split('?')[0];
    if (tab === 'diagrams') {
      window.location.hash = baseHash;
    } else {
      const sp = new URLSearchParams();
      sp.set('tab', tab);
      for (const [k, v] of Object.entries(extraParams)) {
        if (v) sp.set(k, v);
      }
      window.location.hash = `${baseHash}?${sp.toString()}`;
    }
  };

  const {
    project,
    repository,
    analysis,
    version,
    loading,
    error,
    reload,
  } = useRepositoryIntelligence({
    projectId,
    repositoryId,
    analysisId,
    versionId,
  });

  const { role } = useProjectRole(projectId);

  // Delivery status & retry hook
  const deliveryHook = useIntelligenceDelivery(versionId, { projectId });

  // Query, search, and evidence hook
  const queryHook = useIntelligenceQuery(versionId, { projectId });

  // Refresh search status when delivery marks search_projection COMPLETED
  const searchSlotState = deliveryHook.delivery?.slots?.find(
    (s) => s.slot?.kind === 'search_projection' || s.work_kind === 'search_projection'
  )?.state;
  useEffect(() => {
    if (searchSlotState === 'COMPLETED') {
      queryHook.fetchSearchStatus?.();
    }
  }, [searchSlotState]);

  // Restore deep-linked entity in Knowledge Explorer on mount / version load
  useEffect(() => {
    if (!versionId || !projectId || activeTab !== 'knowledge') return;
    const sp = getHashSearchParams();
    const entityIdParam = sp.get('entity_id');
    const logicalIdParam = sp.get('logical_id');
    if (entityIdParam && queryHook.selectedSubject?.record_id !== entityIdParam) {
      queryHook.selectKnowledgeEntity({ record_id: entityIdParam, selector_type: 'record_id' });
    } else if (logicalIdParam && queryHook.selectedSubject?.logical_id !== logicalIdParam) {
      queryHook.selectKnowledgeEntity({ logical_id: logicalIdParam, selector_type: 'logical_id' });
    }
  }, [versionId, projectId, activeTab]);

  if (loading) {
    return (
      <div className="intelligence-page" aria-busy="true">
        <div className="intelligence-loading">
          <p>Loading repository intelligence context...</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="intelligence-page">
        <div className="intelligence-error-card" role="alert">
          <h2 className="intelligence-error-title">Failed to load intelligence workspace</h2>
          <p className="intelligence-error-message">{error.message}</p>
          <div className="intelligence-error-actions">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={reload}
            >
              Retry
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="intelligence-shell">
      <aside className="intelligence-sidebar" aria-label="Workspace navigation">
        <a className="intelligence-sidebar-brand" href="#/projects"><span aria-hidden="true">◇</span> StackSense</a>
        <nav>
          <a href="#/projects"><span aria-hidden="true">▦</span> Projects</a>
          <a href={`#/projects/${projectId}/repositories/${repositoryId}/analyses/${analysisId}`}><span aria-hidden="true">◴</span> Analysis</a>
          <div className="intelligence-sidebar-label">Architecture</div>
          <a href={`#/projects/${projectId}/repositories/${repositoryId}/analyses/${analysisId}/architecture/${versionId}/graph`}><span aria-hidden="true">⌘</span> Explorer</a>
          {[['diagrams', 'Diagrams', '◈'], ['search', 'Search', '⌕'], ['knowledge', 'Knowledge', '▤'], ['reports', 'Reports', '▣']].map(([id, label, icon]) => <button key={id} type="button" className={activeTab === id ? 'active' : ''} onClick={() => handleTabChange(id)}><span aria-hidden="true">{icon}</span> {label}</button>)}
        </nav>
        <div className="intelligence-sidebar-context"><strong>{repository?.name || 'Repository'}</strong><span>Architecture v{version?.sequence_number || 1}</span></div>
      </aside>
    <div className="intelligence-page">
      <IntelligenceHeader
        project={project}
        repository={repository}
        analysis={analysis}
        version={version}
        activeTab={activeTab}
        onTabChange={handleTabChange}
      />

      {/* Projection Delivery Strip */}
      <DeliveryStatus
        delivery={deliveryHook.delivery}
        loading={deliveryHook.loading}
        error={deliveryHook.error}
        retrying={deliveryHook.retrying}
        retryError={deliveryHook.retryError}
        onRetry={deliveryHook.retryWorkItem}
        userRole={role}
      />

      <main className="intelligence-workspace">
        <IntelligenceErrorBoundary key={activeTab}>
          <div className="intelligence-panel-container">
            {activeTab === 'diagrams' && (
              <section
                id="panel-diagrams"
                role="tabpanel"
                aria-labelledby="tab-diagrams"
                className="intelligence-panel"
              >
                <DiagramPanel
                  versionId={versionId}
                  projectId={projectId}
                  delivery={deliveryHook.delivery}
                  deliveryLoading={deliveryHook.loading}
                  retrying={deliveryHook.retrying}
                  onRetry={deliveryHook.retryWorkItem}
                  userRole={role}
                  architectureModelUrl={`#/projects/${projectId}/repositories/${repositoryId}/analyses/${analysisId}/architecture/${versionId}`}
                  onSelectSubject={(ref) => {
                    if (!ref) {
                      queryHook.closeEvidence();
                      return;
                    }
                    queryHook.openEvidence({
                      entity_id: ref.id,
                      name: ref.name || ref.id,
                    });
                  }}
                />
              </section>
            )}

            {activeTab === 'search' && (
              <section
                id="panel-search"
                role="tabpanel"
                aria-labelledby="tab-search"
                className="intelligence-panel"
              >
                <SearchPanel
                  searchQuery={queryHook.searchQuery}
                  setSearchQuery={queryHook.setSearchQuery}
                  searchCategory={queryHook.searchCategory}
                  onCategoryChange={queryHook.changeSearchCategory}
                  searchSort={queryHook.searchSort}
                  onSortChange={queryHook.changeSearchSort}
                  searchFilters={queryHook.searchFilters}
                  setSearchFilters={queryHook.changeSearchFilters}
                  searchStatus={queryHook.searchStatus}
                  searchPage={queryHook.searchPage}
                  searchLoading={queryHook.searchLoading}
                  searchError={queryHook.searchError}
                  searchCursorIndex={queryHook.searchCursorIndex}
                  hasMoreSearch={queryHook.hasMoreSearch}
                  onSearch={queryHook.executeSearch}
                  onClearSearch={queryHook.clearSearch}
                  onNextPage={queryHook.nextSearchPage}
                  onPrevPage={queryHook.prevSearchPage}
                  onInspectSubject={(subj) => {
                    if (subj.record_kind === 'relationship') {
                      queryHook.openEvidence({
                        relationship_id: subj.record_id,
                        name: subj.name || 'Relationship Evidence',
                      });
                      return;
                    }
                    setCameFromSearch(true);
                    handleTabChange('knowledge', {
                      ...(subj.logical_id ? { logical_id: subj.logical_id } : {}),
                    });
                    queryHook.selectKnowledgeEntity({
                      record_id: subj.record_id,
                      logical_id: subj.logical_id,
                      selector_type: subj.record_id ? 'record_id' : 'logical_id',
                    });
                  }}
                  onOpenEvidence={(subj) => queryHook.openEvidence(subj)}
                />
              </section>
            )}

            {activeTab === 'knowledge' && (
              <section
                id="panel-knowledge"
                role="tabpanel"
                aria-labelledby="tab-knowledge"
                className="intelligence-panel"
              >
                <KnowledgePanel
                  candidateQuery={queryHook.candidateQuery}
                  setCandidateQuery={queryHook.setCandidateQuery}
                  candidateResults={queryHook.candidateResults}
                  candidateLoading={queryHook.candidateLoading}
                  candidateError={queryHook.candidateError}
                  onSearchCandidates={queryHook.searchKnowledgeCandidates}
                  ambiguityCandidates={queryHook.ambiguityCandidates}
                  selectedSubject={queryHook.selectedSubject}
                  onSelectEntity={async (sel) => {
                    const resolved = await queryHook.selectKnowledgeEntity(sel);
                    if (resolved?.record_id) {
                      handleTabChange('knowledge', { entity_id: resolved.record_id });
                    }
                  }}
                  onClearSelection={() => {
                    queryHook.clearKnowledgeSelection();
                    handleTabChange('knowledge');
                  }}
                  knowledgeLoading={queryHook.knowledgeLoading}
                  knowledgeError={queryHook.knowledgeError}
                  knowledgeTab={queryHook.knowledgeTab}
                  onTabChange={queryHook.changeKnowledgeTab}
                  relationshipsState={queryHook.relationshipsState}
                  dependenciesState={queryHook.dependenciesState}
                  dependentsState={queryHook.dependentsState}
                  containmentState={queryHook.containmentState}
                  pathsState={queryHook.pathsState}
                  entityEvidenceState={queryHook.entityEvidenceState}
                  onLoadTab={queryHook.loadKnowledgeTab}
                  onQueryPaths={queryHook.queryBoundedPaths}
                  contextBundle={queryHook.contextBundle}
                  onCloseContext={queryHook.clearContextBundle}
                  contextLoading={queryHook.contextLoading}
                  contextError={queryHook.contextError}
                  onAssembleContext={queryHook.assembleContext}
                  onOpenEvidence={(subj) => queryHook.openEvidence(subj)}
                  graphUrl={`#/projects/${projectId}/repositories/${repositoryId}/analyses/${analysisId}/architecture/${versionId}/graph`}
                  architectureModelUrl={`#/projects/${projectId}/repositories/${repositoryId}/analyses/${analysisId}/architecture/${versionId}`}
                  cameFromSearch={cameFromSearch}
                  onBackToSearch={() => {
                    setCameFromSearch(false);
                    handleTabChange('search');
                  }}
                />
              </section>
            )}

            {activeTab === 'reports' && (
              <section
                id="panel-reports"
                role="tabpanel"
                aria-labelledby="tab-reports"
                className="intelligence-panel"
              >
                <ReportPanel
                  versionId={versionId}
                  projectId={projectId}
                />
              </section>
            )}
          </div>
        </IntelligenceErrorBoundary>
      </main>

      {/* Shared Bounded Evidence Drawer */}
      <EvidencePanel
        evidenceSubject={queryHook.evidenceSubject}
        evidencePage={queryHook.evidencePage}
        evidenceLoading={queryHook.evidenceLoading}
        evidenceError={queryHook.evidenceError}
        evidenceCursorIndex={queryHook.evidenceCursorIndex}
        hasMoreEvidence={queryHook.hasMoreEvidence}
        onNextPage={queryHook.nextEvidencePage}
        onPrevPage={queryHook.prevEvidencePage}
        onClose={queryHook.closeEvidence}
      />
    </div>
    </div>
  );
}
