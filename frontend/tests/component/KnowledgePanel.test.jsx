import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { KnowledgePanel } from '../../src/components/intelligence/KnowledgePanel.jsx';

describe('KnowledgePanel Architecture Knowledge Explorer', () => {
  const defaultProps = {
    candidateQuery: '',
    setCandidateQuery: vi.fn(),
    candidateResults: null,
    candidateLoading: false,
    candidateError: null,
    onSearchCandidates: vi.fn(),
    ambiguityCandidates: null,
    selectedSubject: null,
    onSelectEntity: vi.fn(),
    onClearSelection: vi.fn(),
    knowledgeLoading: false,
    knowledgeError: null,
    knowledgeTab: 'relationships',
    onTabChange: vi.fn(),
    relationshipsState: { data: null, loading: false, error: null, loadedForId: null },
    dependenciesState: { data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false },
    dependentsState: { data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false },
    containmentState: { data: null, loading: false, error: null, loadedForId: null, graphUnavailable: false },
    pathsState: { data: null, loading: false, error: null, targetId: null },
    entityEvidenceState: { page: null, loading: false, error: null, cursorStack: [null], cursorIndex: 0, loadedForId: null },
    onLoadTab: vi.fn(),
    onQueryPaths: vi.fn(),
    contextBundle: null,
    contextLoading: false,
    contextError: null,
    onAssembleContext: vi.fn(),
    onOpenEvidence: vi.fn(),
    graphUrl: '#/graph',
    architectureModelUrl: '#/model',
    cameFromSearch: false,
    onBackToSearch: vi.fn(),
  };

  const sampleSubject = {
    record_id: '11111111-1111-4111-8111-111111111111',
    logical_id: 'architecture://app/fastapi',
    name: 'FastAPI application',
    kind: 'application',
    status: 'supported',
    namespace: ['repository_root'],
    metadata: { framework: 'fastapi', application_namespace: 'root:fastapi' },
    evidence_count: 100,
    evidence_references: [],
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders searchable entity selector and submits candidate search', () => {
    render(<KnowledgePanel {...defaultProps} candidateQuery="fast" />);

    const input = screen.getByPlaceholderText(/Search an application, service, database, component, module/i);
    expect(input).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Find Entity/i }));
    expect(defaultProps.onSearchCandidates).toHaveBeenCalledWith('fast');
  });

  it('renders candidate list and ambiguity choices without auto-selecting', () => {
    render(
      <KnowledgePanel
        {...defaultProps}
        candidateQuery="postgres"
        candidateResults={[
          {
            canonical_reference: 'architecture://db/postgres',
            name: 'PostgreSQL (postgres, declared)',
            kind: 'database',
            status: 'supported',
            safe_metadata: {},
          },
        ]}
        ambiguityCandidates={[
          { record_id: 'uuid-1', logical_id: 'architecture://a', name: 'Service A', kind: 'service' },
          { record_id: 'uuid-2', logical_id: 'architecture://b', name: 'Service B', kind: 'service' },
        ]}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: /Explore →/i }));
    expect(defaultProps.onSelectEntity).toHaveBeenCalledWith(
      expect.objectContaining({ logical_id: 'architecture://db/postgres' })
    );

    expect(screen.getByText('Service A')).toBeInTheDocument();
    expect(screen.getByText('Service B')).toBeInTheDocument();
  });

  it('renders selected subject card, outgoing/incoming relationships, and relationship inspector', () => {
    const rels = [
      {
        record_id: 'rel-1',
        logical_id: 'architecture://rel/1',
        kind: 'persists_to',
        status: 'supported',
        source_logical_id: 'architecture://app/fastapi',
        target_logical_id: 'architecture://db/postgres',
        source_name: 'FastAPI application',
        target_name: 'PostgreSQL',
        evidence_references: ['ev-1'],
      },
      {
        record_id: 'rel-2',
        logical_id: 'architecture://rel/2',
        kind: 'calls',
        status: 'confirmed',
        source_logical_id: 'architecture://worker/celery',
        target_logical_id: 'architecture://app/fastapi',
        source_name: 'Celery Worker',
        target_name: 'FastAPI application',
        evidence_references: ['ev-2'],
      },
    ];

    render(
      <KnowledgePanel
        {...defaultProps}
        selectedSubject={sampleSubject}
        cameFromSearch={true}
        relationshipsState={{
          data: { relationships: rels },
          loading: false,
          error: null,
          loadedForId: sampleSubject.record_id,
        }}
      />
    );

    expect(screen.getByText('FastAPI application')).toBeInTheDocument();
    expect(screen.getByText('APPLICATION')).toBeInTheDocument();
    expect(screen.getByText('FastAPI application → PostgreSQL')).toBeInTheDocument();
    expect(screen.getByText('Celery Worker → FastAPI application')).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: /Inspect ↗/i })[0]);
    expect(screen.getByRole('region', { name: /Relationship Inspector/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Back to Search/i }));
    expect(defaultProps.onBackToSearch).toHaveBeenCalledTimes(1);
  });

  it('renders dependencies/dependents with graph-unavailable fallback and components tab', () => {
    const { rerender } = render(
      <KnowledgePanel
        {...defaultProps}
        selectedSubject={sampleSubject}
        knowledgeTab="dependencies"
        relationshipsState={{
          data: {
            relationships: [
              {
                record_id: 'rel-1',
                logical_id: 'architecture://rel/1',
                kind: 'depends_on',
                status: 'supported',
                source_logical_id: 'architecture://app/fastapi',
                target_logical_id: 'architecture://db/neo4j',
                target_name: 'Neo4j',
                target_kind: 'database',
                evidence_references: [],
              },
            ],
          },
          loading: false,
          error: null,
          loadedForId: sampleSubject.record_id,
        }}
        dependenciesState={{
          data: null,
          loading: false,
          error: null,
          loadedForId: sampleSubject.record_id,
          graphUnavailable: true,
        }}
      />
    );

    expect(screen.getByText(/Graph projection \(Neo4j\) is currently unavailable/i)).toBeInTheDocument();
    expect(screen.getByText('Neo4j')).toBeInTheDocument();

    rerender(
      <KnowledgePanel
        {...defaultProps}
        selectedSubject={{ ...sampleSubject, kind: 'database', name: 'PostgreSQL' }}
        knowledgeTab="components"
        containmentState={{
          data: { facts: [] },
          loading: false,
          error: null,
          loadedForId: sampleSubject.record_id,
          graphUnavailable: false,
        }}
      />
    );

    expect(screen.getByText(/does not contain child components/i)).toBeInTheDocument();
  });

  it('renders evidence tab and inspectable ContextBundle with resolved_subjects', () => {
    const bundle = {
      c3_version: '1.0.0',
      outcome: 'complete',
      semantic_digest: 'abc123def456',
      scope: { architecture_version_id: '73a3f114-82bd-5c87-bc08-d9decdf8262d' },
      resolved_subjects: [
        { state: 'resolved', selected_id: sampleSubject.record_id, selected_logical_id: 'architecture://app/fastapi', selected_kind: 'application' },
      ],
      facts: [{ record_id: sampleSubject.record_id, name: 'FastAPI application', kind: 'application', status: 'supported', evidence_count: 100 }],
      relationships: [],
      evidence: [{ record_id: 'ev-1', path: 'backend/api/app.py', source_record_type: 'framework_fact', strength: 'framework_structural', polarity: 'supporting' }],
      unresolved: [],
      conflicts: [],
      omissions: [],
      coverage: { considered_count: 2, selected_count: 2, scanned_count: 10, truncated: false, exhausted: true },
    };

    render(
      <KnowledgePanel
        {...defaultProps}
        selectedSubject={sampleSubject}
        knowledgeTab="evidence"
        entityEvidenceState={{
          page: {
            items: [
              {
                record_id: 'ev-1',
                logical_id: 'ev://1',
                path: 'backend/api/app.py',
                source_record_type: 'framework_fact',
                strength: 'framework_structural',
                polarity: 'supporting',
                producer_id: 'python-ast',
                range_data: { start_line: 10, end_line: 25 },
              },
            ],
            next_cursor: null,
          },
          loading: false,
          error: null,
          cursorStack: [null],
          cursorIndex: 0,
          loadedForId: sampleSubject.record_id,
        }}
        contextBundle={bundle}
      />
    );

    expect(screen.getByText('backend/api/app.py')).toBeInTheDocument();
    expect(screen.getByText(/Lines 10–25/)).toBeInTheDocument();
    expect(screen.getByRole('region', { name: /Assembled Context Bundle/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Subjects\s*1/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: /Evidence\s*1$/i }));
    expect(screen.getAllByText('backend/api/app.py').length).toBeGreaterThanOrEqual(2);
  });
});
