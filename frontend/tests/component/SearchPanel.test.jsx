import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { SearchPanel } from '../../src/components/intelligence/SearchPanel.jsx';

describe('SearchPanel Component', () => {
  const defaultProps = {
    searchQuery: '',
    setSearchQuery: vi.fn(),
    searchCategory: 'entity',
    onCategoryChange: vi.fn(),
    searchSort: 'relevance',
    onSortChange: vi.fn(),
    searchFilters: { entity_kinds: [], statuses: [], document_kinds: ['entity'] },
    setSearchFilters: vi.fn(),
    searchStatus: {
      freshness: 'CURRENT',
      resource_state: 'COMPLETED',
      is_readable: true,
    },
    searchPage: null,
    searchLoading: false,
    searchError: null,
    searchCursorIndex: 0,
    hasMoreSearch: false,
    onSearch: vi.fn(),
    onClearSearch: vi.fn(),
    onNextPage: vi.fn(),
    onPrevPage: vi.fn(),
    onInspectSubject: vi.fn(),
    onOpenEvidence: vi.fn(),
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders unified search input, category tabs, and filter dropdowns', () => {
    render(<SearchPanel {...defaultProps} />);

    expect(
      screen.getByPlaceholderText(/Search applications, components, services, databases, APIs, relationships/i)
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Search$/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Entities/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Relationships/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Evidence/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/Entity type/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Evidence status/i)).toBeInTheDocument();
  });

  it('submits search on button click and clears query when clear button is clicked', () => {
    render(<SearchPanel {...defaultProps} searchQuery="fast" />);

    fireEvent.click(screen.getByRole('button', { name: /^Search$/i }));
    expect(defaultProps.onSearch).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Clear search/i }));
    expect(defaultProps.onClearSearch).toHaveBeenCalledTimes(1);
  });

  it('switches categories and updates entity type / status filters', () => {
    render(<SearchPanel {...defaultProps} searchQuery="postgres" />);

    fireEvent.click(screen.getByRole('tab', { name: /Relationships/i }));
    expect(defaultProps.onCategoryChange).toHaveBeenCalledWith('relationship');

    fireEvent.change(screen.getByLabelText(/Entity type/i), { target: { value: 'database' } });
    expect(defaultProps.setSearchFilters).toHaveBeenCalledWith({
      entity_kinds: ['database'],
      statuses: [],
      document_kinds: ['entity'],
    });
  });

  it('renders entity cards with grounded metadata and navigation actions without raw URIs or scores', () => {
    const searchPage = {
      total_hits: 1,
      took_ms: 12,
      category_counts: { entity: 1, relationship: 4, evidence: 2 },
      items: [
        {
          knowledge_key: 'key-1',
          canonical_reference: 'architecture://project/p/repository/r/service/application~root%3Afastapi/backend%2Fpayment.py~service',
          document_kind: 'entity',
          title: 'Payment Service',
          kind: 'service',
          status: 'confirmed',
          namespace: 'application.root:fastapi',
          safe_metadata: { framework: 'fastapi', path: 'backend/payment.py' },
          evidence_ids: ['11111111-1111-4111-8111-111111111111'],
          score: 1.98,
        },
      ],
    };

    render(<SearchPanel {...defaultProps} searchQuery="payment" searchPage={searchPage} />);

    expect(screen.getByText('Payment Service')).toBeInTheDocument();
    expect(screen.getByText('SERVICE')).toBeInTheDocument();
    expect(screen.getByText('Confirmed', { selector: '.status-badge' })).toBeInTheDocument();
    expect(screen.getByText('backend/payment.py')).toBeInTheDocument();
    expect(screen.getByText(/Parent: FastAPI application/)).toBeInTheDocument();
    expect(screen.queryByText(/Score:/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/architecture:\/\//i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Open entity/i }));
    expect(defaultProps.onInspectSubject).toHaveBeenCalledWith({
      logical_id: 'architecture://project/p/repository/r/service/application~root%3Afastapi/backend%2Fpayment.py~service',
      record_kind: 'entity',
    });

    fireEvent.click(screen.getByRole('button', { name: /^Evidence$/i }));
    expect(defaultProps.onOpenEvidence).toHaveBeenCalledWith({
      evidence_ids: ['11111111-1111-4111-8111-111111111111'],
      name: 'Payment Service',
    });
  });

  it('renders relationship cards with resolved source and target names', () => {
    const searchPage = {
      total_hits: 1,
      category_counts: { entity: 1, relationship: 1, evidence: 0 },
      items: [
        {
          knowledge_key: 'rel-1',
          canonical_reference: 'architecture://rel/1',
          document_kind: 'relationship',
          title: 'architecture://src -> architecture://tgt',
          kind: 'persists_to',
          status: 'supported',
          source_title: 'Access Service',
          source_kind: 'service',
          target_title: 'PostgreSQL (postgres, declared)',
          target_kind: 'database',
          evidence_ids: [],
        },
      ],
    };

    render(
      <SearchPanel
        {...defaultProps}
        searchCategory="relationship"
        searchQuery="postgres"
        searchPage={searchPage}
      />
    );

    expect(screen.getByText('Access Service → PostgreSQL (postgres, declared)')).toBeInTheDocument();
    expect(screen.getByText('PERSISTS TO')).toBeInTheDocument();
    expect(screen.getByText('Supported', { selector: '.status-badge' })).toBeInTheDocument();
    expect(screen.queryByText(/architecture:\/\//i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Inspect relationship/i }));
    expect(defaultProps.onInspectSubject).toHaveBeenCalledWith({
      logical_id: 'architecture://rel/1',
      record_kind: 'relationship',
    });
  });

  it('renders evidence cards with path and line range', () => {
    const searchPage = {
      total_hits: 1,
      category_counts: { entity: 0, relationship: 0, evidence: 1 },
      items: [
        {
          knowledge_key: 'ev-1',
          canonical_reference: 'evidence://snap/1',
          document_kind: 'evidence',
          title: 'backend/platform/database.py',
          kind: 'reference_fact',
          status: 'direct_source',
          source_reference: {
            path: 'backend/platform/database.py',
            source_record_type: 'reference_fact',
            source_range: { start_line: 20, end_line: 45 },
            producer_id: 'python-ast',
            strength: 'direct_source',
            polarity: 'supporting',
          },
          evidence_ids: [],
        },
      ],
    };

    render(
      <SearchPanel
        {...defaultProps}
        searchCategory="evidence"
        searchQuery="database.py"
        searchPage={searchPage}
      />
    );

    expect(screen.getByText('backend/platform/database.py')).toBeInTheDocument();
    expect(screen.getByText(/Lines 20–45/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Inspect evidence/i }));
    expect(screen.getByText(/supporting/)).toBeInTheDocument();
  });

  it('renders loading, empty, error, and pagination states', () => {
    const { rerender } = render(<SearchPanel {...defaultProps} searchLoading={true} />);
    expect(screen.getByText(/Searching architecture/i)).toBeInTheDocument();

    rerender(<SearchPanel {...defaultProps} searchError="Search failed" />);
    expect(screen.getByRole('alert')).toHaveTextContent('Search failed');

    rerender(
      <SearchPanel
        {...defaultProps}
        searchQuery="nonexistent"
        searchPage={{ total_hits: 0, items: [] }}
      />
    );
    expect(screen.getByText(/No entities match/i)).toBeInTheDocument();

    rerender(
      <SearchPanel
        {...defaultProps}
        searchQuery="service"
        searchPage={{
          total_hits: 25,
          items: [{ knowledge_key: 'k1', canonical_reference: 'a', document_kind: 'entity', title: 'Item 1' }],
        }}
        searchCursorIndex={1}
        hasMoreSearch={true}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /Previous/i }));
    expect(defaultProps.onPrevPage).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Next/i }));
    expect(defaultProps.onNextPage).toHaveBeenCalledTimes(1);
  });
});
