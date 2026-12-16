/**
 * useIntelligenceQuery Hook
 *
 * Manages C1 Lexical Search, C3 Knowledge Queries, Context Assembly, and Evidence resolution.
 * Enforces sequential request ordering, aborts stale requests, maintains cursor stacks
 * for forward/backward pagination, and gracefully handles 409/410 cursor expiration.
 */
import { useState, useEffect, useRef, useCallback } from 'react';
import { knowledgeService } from '../services/knowledgeService.js';

export function useIntelligenceQuery(versionId, {
  projectId,
  initialSearchQuery = '',
} = {}) {
  // --- 1. Search State (C1) ---
  const [searchQuery, setSearchQuery] = useState(initialSearchQuery);
  const [searchCategory, setSearchCategory] = useState('entity'); // 'entity' | 'relationship' | 'evidence'
  const [searchSort, setSearchSort] = useState('relevance'); // 'relevance' | 'name_asc'
  const [searchFilters, setSearchFilters] = useState({
    entity_kinds: [],
    statuses: [],
    document_kinds: ['entity'],
  });
  const [searchStatus, setSearchStatus] = useState(null);
  const [searchPage, setSearchPage] = useState(null);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState(null);

  // Search cursor stack for pagination: [null, "cursor1", "cursor2"]
  const [searchCursorStack, setSearchCursorStack] = useState([null]);
  const [searchCursorIndex, setSearchCursorIndex] = useState(0);

  const searchSeqRef = useRef(0);
  const searchAbortRef = useRef(null);
  const searchIdentityRef = useRef(null);

  // --- 2. Knowledge Explorer State (C3) ---
  const [selectorType, setSelectorType] = useState('entity_name'); // 'exact_id' | 'logical_id' | 'entity_name'
  const [selectorValue, setSelectorValue] = useState('');
  const [operation, setOperation] = useState('lookup');
  const [knowledgeResponse, setKnowledgeResponse] = useState(null);
  const [knowledgeLoading, setKnowledgeLoading] = useState(false);
  const [knowledgeError, setKnowledgeError] = useState(null);

  // Knowledge Explorer candidate discovery & selected subject
  const [candidateQuery, setCandidateQuery] = useState('');
  const [candidateResults, setCandidateResults] = useState(null);
  const [candidateLoading, setCandidateLoading] = useState(false);
  const [candidateError, setCandidateError] = useState(null);
  const [ambiguityCandidates, setAmbiguityCandidates] = useState(null);
  const [selectedSubject, setSelectedSubject] = useState(null);
  const [knowledgeTab, setKnowledgeTab] = useState('relationships'); // 'relationships' | 'dependencies' | 'components' | 'evidence'

  // Per-tab investigation states (cached per selected entity)
  const [relationshipsState, setRelationshipsState] = useState({ data: null, loading: false, error: null, loadedForId: null });
  const [dependenciesState, setDependenciesState] = useState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
  const [dependentsState, setDependentsState] = useState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
  const [containmentState, setContainmentState] = useState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
  const [pathsState, setPathsState] = useState({ data: null, loading: false, error: null, targetId: null });
  const [entityEvidenceState, setEntityEvidenceState] = useState({ page: null, loading: false, error: null, cursorStack: [null], cursorIndex: 0, loadedForId: null });

  // Context Assembly state
  const [contextBundle, setContextBundle] = useState(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState(null);

  const knowledgeSeqRef = useRef(0);
  const knowledgeAbortRef = useRef(null);
  const candidateAbortRef = useRef(null);

  // --- 3. Evidence State (C3) ---
  const [evidenceSubject, setEvidenceSubject] = useState(null); // { entity_id, relationship_id, name }
  const [evidencePage, setEvidencePage] = useState(null);
  const [evidenceLoading, setEvidenceLoading] = useState(false);
  const [evidenceError, setEvidenceError] = useState(null);
  const [evidenceCursorStack, setEvidenceCursorStack] = useState([null]);
  const [evidenceCursorIndex, setEvidenceCursorIndex] = useState(0);

  const evidenceAbortRef = useRef(null);
  const isMountedRef = useRef(true);

  // Cleanup on unmount
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      searchAbortRef.current?.abort();
      knowledgeAbortRef.current?.abort();
      evidenceAbortRef.current?.abort();
    };
  }, []);

  // Fetch search status & capabilities
  const fetchSearchStatus = useCallback(async () => {
    if (!versionId || !projectId) return;
    try {
      const status = await knowledgeService.getSearchStatus(versionId, { projectId });
      if (isMountedRef.current) {
        setSearchStatus(status);
      }
    } catch (err) {
      console.warn('Failed to fetch search capabilities:', err);
    }
  }, [versionId, projectId]);

  useEffect(() => {
    fetchSearchStatus();
  }, [fetchSearchStatus]);

  // Poll search status while index is building/not yet readable
  useEffect(() => {
    if (!versionId || !projectId || !searchStatus) return;
    if (searchStatus.is_readable && searchStatus.freshness !== 'BUILDING') return;
    const timer = setInterval(() => {
      fetchSearchStatus();
    }, 3000);
    return () => clearInterval(timer);
  }, [versionId, projectId, searchStatus, fetchSearchStatus]);

  // Reset search & knowledge state on version or project change to prevent stale-version results
  useEffect(() => {
    searchAbortRef.current?.abort();
    knowledgeAbortRef.current?.abort();
    candidateAbortRef.current?.abort();
    setSearchPage(null);
    setSearchError(null);
    setSearchCursorStack([null]);
    setSearchCursorIndex(0);
    searchIdentityRef.current = null;
    setSelectedSubject(null);
    setAmbiguityCandidates(null);
    setCandidateResults(null);
    setCandidateError(null);
    setKnowledgeResponse(null);
    setKnowledgeError(null);
    setRelationshipsState({ data: null, loading: false, error: null, loadedForId: null });
    setDependenciesState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setDependentsState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setContainmentState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setPathsState({ data: null, loading: false, error: null, targetId: null });
    setEntityEvidenceState({ page: null, loading: false, error: null, cursorStack: [null], cursorIndex: 0, loadedForId: null });
    setContextBundle(null);
    setContextError(null);
  }, [versionId, projectId]);

  // Execute Search
  const executeSearch = useCallback(async (targetCursor = null, targetIndex = 0, overrides = null) => {
    if (!versionId || !projectId) return;
    const effectiveQuery = overrides?.q !== undefined ? overrides.q : searchQuery;
    if (!effectiveQuery.trim()) {
      setSearchError('Enter a search term.');
      return;
    }

    const effectiveCategory = overrides?.category ?? searchCategory;
    const effectiveFilters = overrides?.filters ?? searchFilters;
    const effectiveSort = overrides?.sort ?? searchSort;

    searchAbortRef.current?.abort();
    const controller = new AbortController();
    searchAbortRef.current = controller;

    const currentSeq = ++searchSeqRef.current;
    setSearchLoading(true);
    setSearchError(null);

    try {
      const params = {
        projectId,
        q: effectiveQuery,
        cursor: targetCursor || undefined,
        limit: 10,
        sort: effectiveSort,
        document_kinds: [effectiveCategory],
        entity_kinds: effectiveCategory === 'entity' ? effectiveFilters.entity_kinds : [],
        statuses: effectiveCategory !== 'evidence' ? effectiveFilters.statuses : [],
      };

      const result = await knowledgeService.search(versionId, params, {
        signal: controller.signal,
      });

      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== searchSeqRef.current) return;

      const identity = `${result.scope?.project_id}:${result.scope?.architecture_version_id}:${result.generation_id}:${result.index_uuid}`;
      if (targetCursor && searchIdentityRef.current !== identity) {
        throw new Error('Search generation changed. Start a new search.');
      }
      searchIdentityRef.current = identity;

      setSearchPage(result);
      setSearchCursorIndex(targetIndex);

      // If there's a next cursor and it's not already in stack
      if (targetIndex === 0) {
        setSearchCursorStack(result.next_cursor ? [null, result.next_cursor] : [null]);
      } else if (result.next_cursor && targetIndex === searchCursorStack.length - 1) {
        setSearchCursorStack((prev) => [...prev, result.next_cursor]);
      }
    } catch (err) {
      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== searchSeqRef.current) return;
      const status = err?.status || err?.response?.status;
      if (status === 410) {
        setSearchError('Search cursor expired. Resetting search results.');
        setSearchCursorStack([null]);
        setSearchCursorIndex(0);
      } else if (status === 409) {
        setSearchError('Search index generation changed. Please refresh search capabilities.');
        fetchSearchStatus();
      } else {
        setSearchError(err?.message || 'Search failed.');
      }
    } finally {
      if (isMountedRef.current && currentSeq === searchSeqRef.current) {
        setSearchLoading(false);
      }
    }
  }, [versionId, projectId, searchQuery, searchCategory, searchFilters, searchSort, searchCursorStack.length, fetchSearchStatus]);

  const nextSearchPage = useCallback(() => {
    if (!searchPage?.next_cursor) return;
    const nextIdx = searchCursorIndex + 1;
    executeSearch(searchPage.next_cursor, nextIdx);
  }, [searchPage?.next_cursor, searchCursorIndex, executeSearch]);

  const prevSearchPage = useCallback(() => {
    if (searchCursorIndex <= 0) return;
    const prevIdx = searchCursorIndex - 1;
    const prevCursor = searchCursorStack[prevIdx];
    executeSearch(prevCursor, prevIdx);
  }, [searchCursorIndex, searchCursorStack, executeSearch]);

  const resetSearch = useCallback((overrides = null) => {
    setSearchCursorStack([null]);
    setSearchCursorIndex(0);
    if (!overrides) {
      setSearchPage(null);
    }
    searchIdentityRef.current = null;
    executeSearch(null, 0, overrides);
  }, [executeSearch]);

  const clearSearch = useCallback(() => {
    searchAbortRef.current?.abort();
    setSearchQuery('');
    setSearchPage(null);
    setSearchError(null);
    setSearchCursorStack([null]);
    setSearchCursorIndex(0);
    searchIdentityRef.current = null;
  }, []);

  const changeSearchCategory = useCallback((nextCategory) => {
    setSearchCategory(nextCategory);
    setSearchFilters((prev) => ({ ...prev, document_kinds: [nextCategory] }));
    if (searchQuery.trim()) {
      resetSearch({ category: nextCategory });
    }
  }, [searchQuery, resetSearch]);

  const changeSearchFilters = useCallback((nextFilters) => {
    setSearchFilters(nextFilters);
    if (searchQuery.trim()) {
      resetSearch({ filters: nextFilters });
    }
  }, [searchQuery, resetSearch]);

  const changeSearchSort = useCallback((nextSort) => {
    setSearchSort(nextSort);
    if (searchQuery.trim()) {
      resetSearch({ sort: nextSort });
    }
  }, [searchQuery, resetSearch]);

  const clearKnowledgeCaches = useCallback(() => {
    setRelationshipsState({ data: null, loading: false, error: null, loadedForId: null });
    setDependenciesState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setDependentsState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setContainmentState({ data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false });
    setPathsState({ data: null, loading: false, error: null, targetId: null });
    setEntityEvidenceState({ page: null, loading: false, error: null, cursorStack: [null], cursorIndex: 0, loadedForId: null });
    setContextBundle(null);
    setContextError(null);
  }, []);

  const clearKnowledgeSelection = useCallback(() => {
    knowledgeAbortRef.current?.abort();
    setSelectedSubject(null);
    setAmbiguityCandidates(null);
    setKnowledgeResponse(null);
    setKnowledgeError(null);
    clearKnowledgeCaches();
  }, [clearKnowledgeCaches]);

  const searchKnowledgeCandidates = useCallback(async (rawQuery) => {
    const q = (rawQuery ?? candidateQuery).trim();
    if (!versionId || !projectId || !q) {
      setCandidateResults(null);
      setCandidateError(null);
      return;
    }
    candidateAbortRef.current?.abort();
    const controller = new AbortController();
    candidateAbortRef.current = controller;
    setCandidateLoading(true);
    setCandidateError(null);

    try {
      const page = await knowledgeService.search(
        versionId,
        {
          projectId,
          q,
          document_kinds: ['entity'],
          limit: 10,
        },
        { signal: controller.signal }
      );
      if (!isMountedRef.current || controller.signal.aborted) return;
      setCandidateResults(
        (page.items || []).map((hit) => ({
          canonical_reference: hit.canonical_reference,
          name: hit.title,
          kind: hit.kind,
          status: hit.status,
          namespace: hit.namespace,
          safe_metadata: hit.safe_metadata || {},
          source_reference: hit.source_reference || null,
        }))
      );
    } catch (err) {
      if (!isMountedRef.current || controller.signal.aborted) return;
      // Fallback to canonical entity_name lookup if Search projection is unavailable
      try {
        const res = await knowledgeService.queryKnowledge(
          versionId,
          {
            subject: { selector_type: 'entity_name', record_kind: 'entity', name: q },
            operation: 'lookup',
            graph_depth: 1,
          },
          { projectId, signal: controller.signal }
        );
        if (!isMountedRef.current || controller.signal.aborted) return;
        const cands = res.resolved_subject?.candidates || [];
        if (cands.length > 0) {
          setCandidateResults(
            cands.map((c) => ({
              record_id: c.record_id,
              canonical_reference: c.logical_id,
              name: c.name || c.logical_id,
              kind: c.kind,
              status: c.status,
            }))
          );
        } else if (res.facts?.length > 0) {
          setCandidateResults(
            res.facts.map((f) => ({
              record_id: f.record_id,
              canonical_reference: f.logical_id,
              name: f.name,
              kind: f.kind,
              status: f.status,
              safe_metadata: f.metadata || {},
            }))
          );
        } else {
          setCandidateResults([]);
        }
      } catch (fallbackErr) {
        if (!isMountedRef.current || controller.signal.aborted) return;
        setCandidateError(fallbackErr?.message || err?.message || 'Entity search failed.');
      }
    } finally {
      if (isMountedRef.current && !controller.signal.aborted) {
        setCandidateLoading(false);
      }
    }
  }, [versionId, projectId, candidateQuery]);

  const loadKnowledgeTab = useCallback(async (tab, subject, { cursor = null, cursorIndex = 0, force = false } = {}) => {
    const targetSubj = subject || selectedSubject;
    if (!versionId || !projectId || !targetSubj?.record_id) return;
    const entityId = targetSubj.record_id;
    const subjectSelector = { selector_type: 'record_id', record_kind: 'entity', record_id: entityId };

    if (tab === 'relationships') {
      if (!force && relationshipsState.loadedForId === entityId && relationshipsState.data) return;
      setRelationshipsState((prev) => ({ ...prev, loading: true, error: null }));
      try {
        // Sequential outgoing + incoming queries respect max_concurrent_operations=1
        // and prevent >100 outgoing 'contains' edges from starving incoming relationships.
        const outRes = await knowledgeService.queryKnowledge(
          versionId,
          { subject: subjectSelector, operation: 'relationships', direction: 'outgoing', limit: 100 },
          { projectId }
        );
        const inRes = await knowledgeService.queryKnowledge(
          versionId,
          { subject: subjectSelector, operation: 'relationships', direction: 'incoming', limit: 100 },
          { projectId }
        );
        if (isMountedRef.current) {
          const seenIds = new Set();
          const combined = [];
          for (const rel of [...(outRes.relationships || []), ...(inRes.relationships || [])]) {
            if (!seenIds.has(rel.record_id)) {
              seenIds.add(rel.record_id);
              combined.push(rel);
            }
          }
          setRelationshipsState({
            data: { ...outRes, relationships: combined },
            loading: false,
            error: null,
            loadedForId: entityId,
          });
        }
      } catch (err) {
        if (isMountedRef.current) {
          setRelationshipsState((prev) => ({ ...prev, loading: false, error: err?.message || 'Failed to load relationships.', loadedForId: entityId }));
        }
      }
    } else if (tab === 'dependencies') {
      // Execute sequentially so max_concurrent_operations=1 admission is never exhausted
      if (force || dependenciesState.loadedForId !== entityId) {
        setDependenciesState((prev) => ({ ...prev, loading: true, error: null, graphUnavailable: false }));
        try {
          const res = await knowledgeService.queryKnowledge(
            versionId,
            { subject: subjectSelector, operation: 'dependencies', graph_depth: 1, limit: 100 },
            { projectId }
          );
          if (isMountedRef.current) {
            setDependenciesState({ data: res, loading: false, error: null, loadedForId: entityId, graphUnavailable: false });
          }
        } catch (err) {
          if (isMountedRef.current) {
            const isGraphUnavailable = err?.code === 'retrieval_unavailable' || err?.status === 503;
            setDependenciesState({
              data: null,
              loading: false,
              error: isGraphUnavailable ? null : (err?.message || 'Failed to load dependencies.'),
              loadedForId: entityId,
              graphUnavailable: isGraphUnavailable,
            });
          }
        }
      }
      if (force || dependentsState.loadedForId !== entityId) {
        setDependentsState((prev) => ({ ...prev, loading: true, error: null, graphUnavailable: false }));
        try {
          const res = await knowledgeService.queryKnowledge(
            versionId,
            { subject: subjectSelector, operation: 'dependents', graph_depth: 1, limit: 100 },
            { projectId }
          );
          if (isMountedRef.current) {
            setDependentsState({ data: res, loading: false, error: null, loadedForId: entityId, graphUnavailable: false });
          }
        } catch (err) {
          if (isMountedRef.current) {
            const isGraphUnavailable = err?.code === 'retrieval_unavailable' || err?.status === 503;
            setDependentsState({
              data: null,
              loading: false,
              error: isGraphUnavailable ? null : (err?.message || 'Failed to load dependents.'),
              loadedForId: entityId,
              graphUnavailable: isGraphUnavailable,
            });
          }
        }
      }
    } else if (tab === 'components') {
      if (!force && containmentState.loadedForId === entityId && (containmentState.data || containmentState.graphUnavailable)) return;
      setContainmentState((prev) => ({ ...prev, loading: true, error: null, graphUnavailable: false }));
      try {
        const res = await knowledgeService.queryKnowledge(
          versionId,
          { subject: subjectSelector, operation: 'containment', containment_direction: 'children', graph_depth: 1, limit: 100 },
          { projectId }
        );
        if (isMountedRef.current) {
          setContainmentState({ data: res, loading: false, error: null, loadedForId: entityId, graphUnavailable: false });
        }
      } catch (err) {
        if (!isMountedRef.current) return;
        const isGraphUnavailable = err?.code === 'retrieval_unavailable' || err?.status === 503;
        setContainmentState({
          data: null,
          loading: false,
          error: isGraphUnavailable ? null : (err?.message || 'Failed to load components.'),
          loadedForId: entityId,
          graphUnavailable: isGraphUnavailable,
        });
      }
    } else if (tab === 'evidence') {
      if (!force && !cursor && entityEvidenceState.loadedForId === entityId && entityEvidenceState.page) return;
      setEntityEvidenceState((prev) => ({ ...prev, loading: true, error: null }));
      try {
        const page = await knowledgeService.getEvidence(versionId, {
          projectId,
          entity_id: [entityId],
          limit: 20,
          cursor: cursor || undefined,
        });
        if (!isMountedRef.current) return;
        setEntityEvidenceState((prev) => {
          const stack = cursorIndex === 0
            ? (page.next_cursor ? [null, page.next_cursor] : [null])
            : (page.next_cursor && cursorIndex === prev.cursorStack.length - 1 ? [...prev.cursorStack, page.next_cursor] : prev.cursorStack);
          return {
            page,
            loading: false,
            error: null,
            cursorStack: stack,
            cursorIndex,
            loadedForId: entityId,
          };
        });
      } catch (err) {
        if (isMountedRef.current) {
          setEntityEvidenceState((prev) => ({ ...prev, loading: false, error: err?.message || 'Failed to load evidence.', loadedForId: entityId }));
        }
      }
    }
  }, [
    versionId,
    projectId,
    selectedSubject,
    relationshipsState.loadedForId,
    relationshipsState.data,
    dependenciesState.loadedForId,
    dependentsState.loadedForId,
    containmentState.loadedForId,
    containmentState.data,
    containmentState.graphUnavailable,
    entityEvidenceState.loadedForId,
    entityEvidenceState.page,
  ]);

  const changeKnowledgeTab = useCallback((nextTab) => {
    setKnowledgeTab(nextTab);
    if (selectedSubject) {
      loadKnowledgeTab(nextTab, selectedSubject);
    }
  }, [selectedSubject, loadKnowledgeTab]);

  const selectKnowledgeEntity = useCallback(async ({ record_id, logical_id, name, selector_type } = {}) => {
    if (!versionId || !projectId) return null;
    const type = selector_type || (record_id ? 'record_id' : logical_id ? 'logical_id' : 'entity_name');
    const val = (record_id || logical_id || name || '').trim();
    if (!val) return null;

    knowledgeAbortRef.current?.abort();
    const controller = new AbortController();
    knowledgeAbortRef.current = controller;
    const currentSeq = ++knowledgeSeqRef.current;

    setKnowledgeLoading(true);
    setKnowledgeError(null);
    setAmbiguityCandidates(null);
    setCandidateResults(null);
    clearKnowledgeCaches();

    try {
      const subject = {
        selector_type: type,
        record_kind: 'entity',
        [type === 'record_id' ? 'record_id' : type === 'logical_id' ? 'logical_id' : 'name']: val,
      };
      const res = await knowledgeService.queryKnowledge(
        versionId,
        { subject, operation: 'lookup', graph_depth: 1 },
        { projectId, signal: controller.signal }
      );
      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== knowledgeSeqRef.current) return null;

      setKnowledgeResponse(res);
      const rs = res.resolved_subject;
      if (rs?.state === 'ambiguous') {
        setSelectedSubject(null);
        setAmbiguityCandidates(rs.candidates || []);
        return null;
      }
      if (rs?.state === 'resolved') {
        const fact = res.facts?.[0] || {};
        const subjObj = {
          record_id: rs.selected_id,
          logical_id: rs.selected_logical_id,
          name: fact.name || name || rs.selected_logical_id,
          kind: fact.kind || rs.selected_kind,
          status: fact.status || null,
          namespace: fact.namespace || null,
          metadata: fact.metadata || {},
          evidence_count: fact.evidence_count ?? 0,
          evidence_references: fact.evidence_references || [],
        };
        setSelectedSubject(subjObj);
        setSelectorType('logical_id');
        setSelectorValue(rs.selected_logical_id || rs.selected_id);
        loadKnowledgeTab(knowledgeTab, subjObj, { force: true });
        return subjObj;
      }
      setKnowledgeError(`Subject could not be resolved (${rs?.state || 'not_found'}).`);
      return null;
    } catch (err) {
      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== knowledgeSeqRef.current) return null;
      setKnowledgeError(err?.message || 'Failed to resolve entity.');
      return null;
    } finally {
      if (isMountedRef.current && currentSeq === knowledgeSeqRef.current) {
        setKnowledgeLoading(false);
      }
    }
  }, [versionId, projectId, clearKnowledgeCaches, knowledgeTab, loadKnowledgeTab]);

  const queryBoundedPaths = useCallback(async (targetEntityId) => {
    if (!versionId || !projectId || !selectedSubject?.record_id || !targetEntityId) return;
    setPathsState({ data: null, loading: true, error: null, targetId: targetEntityId });
    try {
      const res = await knowledgeService.queryKnowledge(
        versionId,
        {
          subject: { selector_type: 'record_id', record_kind: 'entity', record_id: selectedSubject.record_id },
          target: { selector_type: 'record_id', record_kind: 'entity', record_id: targetEntityId },
          operation: 'paths',
          graph_depth: 3,
          limit: 25,
        },
        { projectId }
      );
      if (isMountedRef.current) {
        setPathsState({ data: res, loading: false, error: null, targetId: targetEntityId });
      }
    } catch (err) {
      if (isMountedRef.current) {
        setPathsState({ data: null, loading: false, error: err?.message || 'Path query failed.', targetId: targetEntityId });
      }
    }
  }, [versionId, projectId, selectedSubject?.record_id]);

  // Execute Knowledge Query (preserved for direct callers / tests)
  const executeKnowledgeQuery = useCallback(async (override = null) => {
    const type = override?.type || selectorType;
    const value = override?.value || selectorValue;
    if (!versionId || !projectId || !value.trim()) return;

    knowledgeAbortRef.current?.abort();
    const controller = new AbortController();
    knowledgeAbortRef.current = controller;

    const currentSeq = ++knowledgeSeqRef.current;
    setKnowledgeLoading(true);
    setKnowledgeError(null);
    setKnowledgeResponse(null);

    try {
      const subject = {
        selector_type: type,
        record_kind: override?.record_kind || 'entity',
        [type === 'record_id' ? 'record_id' : type === 'logical_id' ? 'logical_id' : 'name']: value.trim(),
      };

      const body = {
        subject,
        operation,
        graph_depth: 1,
      };

      const result = await knowledgeService.queryKnowledge(versionId, body, {
        projectId,
        signal: controller.signal,
      });

      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== knowledgeSeqRef.current) return;

      setKnowledgeResponse(result);
    } catch (err) {
      if (!isMountedRef.current || controller.signal.aborted || currentSeq !== knowledgeSeqRef.current) return;
      setKnowledgeError(err?.message || 'Knowledge query failed.');
    } finally {
      if (isMountedRef.current && currentSeq === knowledgeSeqRef.current) {
        setKnowledgeLoading(false);
      }
    }
  }, [versionId, projectId, selectorType, selectorValue, operation]);

  // Execute Context Assembly
  const assembleContext = useCallback(async (subjects) => {
    if (!versionId || !projectId || !subjects || subjects.length === 0) return;

    setContextLoading(true);
    setContextError(null);

    try {
      const body = {
        subjects,
        include_evidence: true,
      };

      const bundle = await knowledgeService.getContext(versionId, body, { projectId });

      if (isMountedRef.current) {
        setContextBundle(bundle);
      }
    } catch (err) {
      if (isMountedRef.current) {
        setContextError(err?.message || 'Context assembly failed.');
      }
    } finally {
      if (isMountedRef.current) {
        setContextLoading(false);
      }
    }
  }, [versionId, projectId]);

  // Evidence Management
  const loadEvidence = useCallback(async (subject, targetCursor = null, targetIndex = 0) => {
    if (!versionId || !projectId || !subject) return;

    evidenceAbortRef.current?.abort();
    const controller = new AbortController();
    evidenceAbortRef.current = controller;

    setEvidenceLoading(true);
    setEvidenceError(null);

    try {
      const params = {
        projectId,
        limit: 20,
        cursor: targetCursor || undefined,
        ...(subject.entity_id ? { entity_id: [subject.entity_id] } : {}),
        ...(subject.relationship_id ? { relationship_id: [subject.relationship_id] } : {}),
        ...(subject.evidence_ids?.length ? { evidence_id: subject.evidence_ids } : {}),
      };

      const page = await knowledgeService.getEvidence(versionId, params, {
        signal: controller.signal,
      });

      if (!isMountedRef.current || controller.signal.aborted) return;

      setEvidencePage(page);
      setEvidenceCursorIndex(targetIndex);

      if (targetIndex === 0) {
        setEvidenceCursorStack(page.next_cursor ? [null, page.next_cursor] : [null]);
      } else if (page.next_cursor && targetIndex === evidenceCursorStack.length - 1) {
        setEvidenceCursorStack((prev) => [...prev, page.next_cursor]);
      }
    } catch (err) {
      if (!isMountedRef.current || controller.signal.aborted) return;
      setEvidenceError(err?.message || 'Failed to load evidence.');
    } finally {
      if (isMountedRef.current) {
        setEvidenceLoading(false);
      }
    }
  }, [versionId, projectId, evidenceCursorStack.length]);

  const openEvidence = useCallback((subject) => {
    setEvidenceSubject(subject);
    setEvidenceCursorStack([null]);
    setEvidenceCursorIndex(0);
    loadEvidence(subject, null, 0);
  }, [loadEvidence]);

  const closeEvidence = useCallback(() => {
    evidenceAbortRef.current?.abort();
    setEvidenceSubject(null);
    setEvidencePage(null);
    setEvidenceError(null);
  }, []);

  const nextEvidencePage = useCallback(() => {
    if (!evidencePage?.next_cursor || !evidenceSubject) return;
    const nextIdx = evidenceCursorIndex + 1;
    loadEvidence(evidenceSubject, evidencePage.next_cursor, nextIdx);
  }, [evidencePage?.next_cursor, evidenceSubject, evidenceCursorIndex, loadEvidence]);

  const prevEvidencePage = useCallback(() => {
    if (evidenceCursorIndex <= 0 || !evidenceSubject) return;
    const prevIdx = evidenceCursorIndex - 1;
    const prevCursor = evidenceCursorStack[prevIdx];
    loadEvidence(evidenceSubject, prevCursor, prevIdx);
  }, [evidenceCursorIndex, evidenceSubject, evidenceCursorStack, loadEvidence]);

  return {
    // Search
    searchQuery,
    setSearchQuery,
    searchCategory,
    searchSort,
    searchFilters,
    setSearchFilters,
    searchStatus,
    fetchSearchStatus,
    searchPage,
    searchLoading,
    searchError,
    searchCursorIndex,
    hasMoreSearch: Boolean(searchPage?.next_cursor),
    executeSearch: (overrides = null) => resetSearch(overrides),
    nextSearchPage,
    prevSearchPage,
    resetSearch,
    clearSearch,
    changeSearchCategory,
    changeSearchFilters,
    changeSearchSort,

    // Knowledge Explorer
    selectorType,
    setSelectorType,
    selectorValue,
    setSelectorValue,
    operation,
    setOperation,
    knowledgeResponse,
    knowledgeLoading,
    knowledgeError,
    executeKnowledgeQuery,
    candidateQuery,
    setCandidateQuery,
    candidateResults,
    candidateLoading,
    candidateError,
    ambiguityCandidates,
    selectedSubject,
    knowledgeTab,
    relationshipsState,
    dependenciesState,
    dependentsState,
    containmentState,
    pathsState,
    entityEvidenceState,
    searchKnowledgeCandidates,
    selectKnowledgeEntity,
    clearKnowledgeSelection,
    changeKnowledgeTab,
    loadKnowledgeTab,
    queryBoundedPaths,
    contextBundle,
    clearContextBundle: () => setContextBundle(null),
    contextLoading,
    contextError,
    assembleContext,

    // Evidence
    evidenceSubject,
    evidencePage,
    evidenceLoading,
    evidenceError,
    evidenceCursorIndex,
    hasMoreEvidence: Boolean(evidencePage?.next_cursor),
    openEvidence,
    closeEvidence,
    nextEvidencePage,
    prevEvidencePage,
  };
}
