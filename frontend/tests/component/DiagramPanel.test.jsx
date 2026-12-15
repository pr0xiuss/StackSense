import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { DiagramPanel } from '../../src/components/intelligence/DiagramPanel.jsx';
import { diagramService } from '../../src/services/diagramService.js';
import { architectureService } from '../../src/services/architectureService.js';
import { diagramFixture } from '../diagramFixtures.js';

vi.mock('../../src/services/diagramService.js', () => ({
  diagramService: {
    getDiagrams: vi.fn(),
    getDiagramSummary: vi.fn(),
    getDiagramSpec: vi.fn(),
    getDiagramLayout: vi.fn(),
    viewDiagram: vi.fn(),
    getDiagramMembers: vi.fn(),
    exportDiagramJson: vi.fn(),
    exportDiagramSvg: vi.fn(),
    getLocalPreview: vi.fn(),
    getLocalSpec: vi.fn(),
  },
}));

vi.mock('../../src/services/architectureService.js', () => ({ architectureService: { listEntities: vi.fn() } }));

vi.mock('../../src/components/diagrams/DiagramView.jsx', () => ({
  DiagramView: ({ prepared, onExport, onSelect }) => (
    <div data-testid="mock-diagram-view">
      <h3>Mock DiagramView: {prepared.spec.template}</h3>
      <button onClick={() => onExport?.('svg')}>Mock Export SVG</button>
      <button onClick={() => onSelect?.({ id: 'node-1', name: 'ServiceA' })}>Select Node</button>
    </div>
  ),
}));

vi.mock('../../src/components/diagrams/DiagramCanvas.jsx', () => ({
  DiagramCanvas: ({ spec, onSelect }) => <div data-testid="local-canvas">{spec.template}<button onClick={() => onSelect(spec.nodes[0].entity)}>Select local node</button></div>,
}));
vi.mock('../../src/components/intelligence/OverviewCanvas.jsx', () => ({
  OverviewCanvas: ({ spec, onSelect, onSelectGroup, onShowDetails }) => <div data-testid="local-overview-canvas">{spec.template}<button onClick={() => onSelect(spec.nodes[0].entity)}>Select local node</button><button onClick={() => onSelectGroup({ label: 'Services', boundary: 'Application', members: Array.from({ length: 25 }, (_, i) => ({ ...spec.nodes[0], id: `member-${i}` })) })}>Select group</button><button onClick={onShowDetails}>Open boundary</button></div>,
}));

describe('DiagramPanel Component', () => {
  const fixture = diagramFixture();
  const versionId = fixture.descriptor.reference.scope.architecture_version_id;
  const projectId = fixture.descriptor.reference.scope.project_id;

  beforeEach(() => {
    vi.clearAllMocks();
    diagramService.getLocalPreview.mockImplementation(async (_version, template) => ({ mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...diagramFixture(template) }));
    diagramService.getLocalSpec.mockImplementation(async (_version, template) => ({ mode: 'local_unpublished', spec: diagramFixture(template).spec }));
    architectureService.listEntities.mockResolvedValue({ items: [{ id: fixture.spec.nodes[0].entity.id, name: 'Canonical record', kind: 'service' }], total: 1, limit: 30, offset: 0 });

    diagramService.getDiagrams.mockResolvedValue({
      diagrams: {
        system_overview: { ready: true },
        component_architecture: { ready: true },
        dependency_map: { ready: true },
        data_flow: { ready: false },
      },
    });

    diagramService.getDiagramSummary.mockResolvedValue({
      template: 'system_overview',
      availability: 'READY',
      reference: fixture.descriptor.reference,
    });
    diagramService.exportDiagramJson.mockImplementation(async (_version, template) => diagramFixture(template));

    diagramService.getDiagramSpec.mockResolvedValue({
      template: 'system_overview',
      digest: 'digest-123',
      nodes: [],
      edges: [],
      groups: [],
      legend: [],
      coverage: { view_state: 'COMPLETE', reasons: [] },
    });

    diagramService.getDiagramLayout.mockResolvedValue({
      width: 800,
      height: 600,
      font_notice: 'Standard metrics',
      limitations: [],
    });
  });

  it('renders all four template tabs and loads active diagram', async () => {
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);

    expect(screen.getByRole('tab', { name: /System Overview/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Component Architecture/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Dependency Map/i })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Data Flow/i })).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByTestId('mock-diagram-view')).toBeInTheDocument();
    });

    expect(screen.getByText(/Mock DiagramView: system_overview/i)).toBeInTheDocument();
  });

  it('switches template when tab is clicked', async () => {
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);

    await waitFor(() => {
      expect(screen.getByTestId('mock-diagram-view')).toBeInTheDocument();
    });

    const commTab = screen.getByRole('tab', { name: /Component Architecture/i });
    fireEvent.click(commTab);

    await waitFor(() => {
      expect(diagramService.getDiagramSummary).toHaveBeenCalledWith(
        versionId,
        'component_architecture',
        expect.anything()
      );
    });
  });

  it('propagates onSelectSubject when entity is selected in DiagramView', async () => {
    const handleSelectSubject = vi.fn();

    render(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        onSelectSubject={handleSelectSubject}
      />
    );

    await waitFor(() => {
      expect(screen.getByTestId('mock-diagram-view')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText('Select Node'));

    expect(handleSelectSubject).toHaveBeenCalledWith({
      id: 'node-1',
      name: 'ServiceA',
    });
  });

  it('shows error card without breaking when template diagram fails to load', async () => {
    diagramService.exportDiagramJson.mockRejectedValueOnce(new Error('Spec generation not found'));

    render(<DiagramPanel versionId={versionId} projectId={projectId} />);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });

    expect(screen.getByText(/Spec generation not found/i)).toBeInTheDocument();
  });

  it('reports a diagram that is not scheduled without attempting an export', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'NOT_SCHEDULED',
      canonical_scope: {}, delivery_scope: null, reference: null,
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByTestId('local-canvas')).toHaveTextContent('system_overview');
    expect(diagramService.getLocalPreview).toHaveBeenCalledWith(versionId, 'system_overview', expect.objectContaining({ projectId }));
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(screen.getByText(/not a published artifact/i)).toBeInTheDocument();
    expect(diagramService.exportDiagramJson).not.toHaveBeenCalled();
  });

  it('renders the initial preview with its prepared backend geometry', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByTestId('local-canvas')).toHaveTextContent('system_overview');
    expect(screen.queryByTestId('local-overview-canvas')).not.toBeInTheDocument();
    expect(diagramService.getLocalPreview).toHaveBeenCalledTimes(1);
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
  });

  it('rejects a preview whose saved geometry belongs to a different spec', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    diagramService.getLocalPreview.mockImplementationOnce(async () => {
      const result = diagramFixture();
      return { mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...result, spec: { ...result.spec, semantic_digest: 'changed' } };
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Diagram changed during generation/);
    expect(screen.queryByTestId('local-canvas')).not.toBeInTheDocument();
    expect(diagramService.getLocalPreview).toHaveBeenCalledTimes(1);
  });

  it('requests an exact-version bounded entity view and returns to its parent', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Select local node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Explore this entity' }));
    expect(await screen.findByText(/bounded one-hop view/)).toBeInTheDocument();
    expect(diagramService.getLocalSpec).toHaveBeenLastCalledWith(versionId, 'system_overview', expect.objectContaining({
      projectId, view: expect.objectContaining({ root_ids: [fixture.spec.nodes[0].entity.id], depth: 1, direction: 'outgoing' }),
    }));
    fireEvent.click(screen.getByRole('button', { name: /Previous view/ }));
    expect(screen.queryByText(/bounded one-hop view/)).not.toBeInTheDocument();
    expect(diagramService.getLocalPreview).toHaveBeenCalledTimes(1);
  });

  it('browses the exact canonical version and opens an entity outside the initial diagram', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    await screen.findByTestId('local-canvas');
    fireEvent.click(screen.getByText('Explore architecture & canonical entities'));
    fireEvent.click(screen.getByRole('tab', { name: 'All Canonical Entities' }));
    expect(await screen.findByText('Canonical record')).toBeInTheDocument();
    expect(architectureService.listEntities).toHaveBeenCalledWith(versionId, expect.objectContaining({ projectId, limit: 30, offset: 0 }));
    fireEvent.click(screen.getByRole('button', { name: 'Explore', exact: true }));
    expect(await screen.findByText(/Scoped to Canonical record/)).toBeInTheDocument();
    expect(diagramService.getLocalSpec).toHaveBeenLastCalledWith(versionId, 'system_overview', expect.objectContaining({ view: expect.objectContaining({ root_ids: [fixture.spec.nodes[0].entity.id] }) }));
  });

  it('inspects the current scoped view without opening the original full diagram', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    const scoped = diagramFixture();
    scoped.spec.nodes = [{ ...scoped.spec.nodes[0], id: 'scoped-node', name: 'Scoped only' }];
    diagramService.getLocalSpec.mockResolvedValueOnce({ mode: 'local_unpublished', spec: scoped.spec });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Select local node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Explore this entity' }));
    const selector = await screen.findByLabelText('Inspect in this view');
    expect(screen.getByRole('option', { name: /Scoped only/ })).toBeInTheDocument();
    fireEvent.change(selector, { target: { value: 'scoped-node' } });
    expect(screen.getByText(/bounded one-hop view/)).toBeInTheDocument();
    expect(diagramService.getLocalPreview).toHaveBeenCalledTimes(1);
  });

  it('explains an empty local diagram instead of rendering a blank canvas', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null,
    });
    diagramService.getLocalPreview.mockImplementationOnce(async () => {
      const result = diagramFixture();
      const spec = { ...result.spec, nodes: [], groups: [], edges: [] };
      return { mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...result, spec, layout: { ...result.layout, semantic_digest: spec.semantic_digest } };
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByText('No elements available for this diagram')).toBeInTheDocument();
    expect(screen.getByText(/Check the canonical model and analysis diagnostics/)).toBeInTheDocument();
    expect(screen.queryByTestId('local-canvas')).not.toBeInTheDocument();
  });

  it('does not equate missing data-flow evidence with absence of data movement', async () => {
    diagramService.getDiagramSummary.mockImplementation(async (_version, template) => ({ template, availability: 'NOT_SCHEDULED', reference: null }));
    diagramService.getLocalPreview.mockImplementation(async (_version, template) => {
      const result = diagramFixture(template);
      const spec = { ...result.spec, nodes: [], groups: [], edges: [] };
      return { mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...result, spec, layout: { ...result.layout, semantic_digest: spec.semantic_digest } };
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    fireEvent.click(screen.getByRole('tab', { name: /Data Flow/i }));
    expect(await screen.findByText(/This does not mean the system has no data flows/)).toBeInTheDocument();
  });

  it('does not mask an authorization or integrity failure with a preview', async () => {
    diagramService.getDiagramSummary.mockRejectedValueOnce(new Error('Access denied'));
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByText('Access denied')).toBeInTheDocument();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
  });

  it('does not start local generation if the published status request times out', async () => {
    const error = Object.assign(new Error('Upstream request timed out.'), { status: 504 });
    diagramService.getDiagramSummary.mockRejectedValueOnce(error);
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Upstream request timed out.');
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
  });

  it('does not show a preview when diagram storage is unavailable', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'UNAVAILABLE',
      reason: 'diagram_store_unavailable', reference: null,
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Diagram Unavailable');
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    expect(diagramService.exportDiagramJson).not.toHaveBeenCalled();
  });

  it('does not generate templates locally when storage is unavailable', async () => {
    diagramService.getDiagramSummary.mockImplementation(async (_id, template) => ({
      template, availability: 'UNAVAILABLE', reason: 'diagram_store_unavailable', reference: null,
    }));
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Diagram Unavailable');
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('tab', { name: /Dependency Map/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Diagram Unavailable');
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
  });

  it('downloads the local JSON without claiming a published generation', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null,
    });
    const create = vi.fn(() => 'blob:local-diagram');
    const revoke = vi.fn();
    const originalCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
    const originalRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: create });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revoke });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
      render(<DiagramPanel versionId={versionId} projectId={projectId} />);
      fireEvent.click(await screen.findByRole('button', { name: 'Download full JSON' }));
      await waitFor(() => expect(create).toHaveBeenCalledWith(expect.any(Blob)));
      expect(click).toHaveBeenCalled();
    } finally {
      click.mockRestore();
      if (originalCreate) Object.defineProperty(URL, 'createObjectURL', originalCreate); else delete URL.createObjectURL;
      if (originalRevoke) Object.defineProperty(URL, 'revokeObjectURL', originalRevoke); else delete URL.revokeObjectURL;
    }
  });

  it('displays per-template delivery states and never falls back to local renderer when pipeline is active', async () => {
    diagramService.getDiagramSummary.mockResolvedValue({
      template: 'system_overview',
      availability: 'WAITING',
      reason: 'waiting_on_overview',
      reference: null,
    });
    const delivery = {
      diagrams: [
        { template: 'system_overview', state: 'RUNNING', reason: null, retry_allowed: false, work_id: 'w1' },
        { template: 'component_architecture', state: 'PENDING', reason: 'waiting_on_overview', retry_allowed: false, work_id: 'w2' },
        { template: 'dependency_map', state: 'QUEUED', reason: null, retry_allowed: false, work_id: 'w3' },
        { template: 'data_flow', state: 'RETRYING', reason: 'transient_layout_error', retry_allowed: false, work_id: 'w4' },
      ],
    };
    render(<DiagramPanel versionId={versionId} projectId={projectId} delivery={delivery} />);

    expect(await screen.findByText(/System Overview: Running/i)).toBeInTheDocument();
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    expect(screen.getByText('Waiting')).toBeInTheDocument();
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(screen.getByText('Retrying')).toBeInTheDocument();
    expect(screen.queryByTestId('local-canvas')).not.toBeInTheDocument();
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
  });

  it('automatically loads an accepted diagram as soon as delivery transitions to COMPLETED', async () => {
    diagramService.getDiagramSummary
      .mockResolvedValueOnce({ template: 'system_overview', availability: 'WAITING', reference: null })
      .mockResolvedValueOnce({ template: 'system_overview', availability: 'READY', reference: fixture.descriptor.reference });

    const { rerender } = render(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        delivery={{ diagrams: [{ template: 'system_overview', state: 'RUNNING', work_id: 'w1' }] }}
      />
    );
    expect(await screen.findByText(/System Overview: Running/i)).toBeInTheDocument();

    rerender(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        delivery={{
          diagrams: [{ template: 'system_overview', state: 'COMPLETED', work_id: 'w1', reference: fixture.descriptor.reference }],
        }}
      />
    );

    expect(await screen.findByTestId('mock-diagram-view')).toHaveTextContent('system_overview');
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(1);
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
  });

  it('does not continuously retry a failed accepted-artifact read', async () => {
    diagramService.exportDiagramJson.mockRejectedValue(new Error('Artifact unavailable'));
    render(<DiagramPanel versionId={versionId} projectId={projectId} delivery={{
      diagrams: [{ template: 'system_overview', state: 'COMPLETED', work_id: 'w1', reference: fixture.descriptor.reference }],
    }} />);
    expect(await screen.findByText('Artifact unavailable')).toBeInTheDocument();
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(1);
    const count = diagramService.exportDiagramJson.mock.calls.length;
    await new Promise(resolve => setTimeout(resolve, 100));
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(count);
    fireEvent.click(screen.getByRole('button', { name: 'Retry Loading' }));
    await waitFor(() => expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(count + 1));
  });

  it('reuses cached accepted generation when switching between templates', async () => {
    diagramService.getDiagramSummary.mockImplementation(async (_v, tpl) => ({
      template: tpl,
      availability: 'READY',
      reference: diagramFixture(tpl).descriptor.reference,
    }));

    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    await waitFor(() => expect(screen.getByTestId('mock-diagram-view')).toHaveTextContent('system_overview'));
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('tab', { name: /Component Architecture/i }));
    await waitFor(() => expect(screen.getByTestId('mock-diagram-view')).toHaveTextContent('component_architecture'));
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('tab', { name: /System Overview/i }));
    await waitFor(() => expect(screen.getByTestId('mock-diagram-view')).toHaveTextContent('system_overview'));
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(2);
  });

  it('reopens the same accepted generation in a fresh panel instance without preview generation', async () => {
    const accepted = fixture.descriptor.reference;
    const delivery = {
      diagrams: [{
        template: 'system_overview',
        state: 'COMPLETED',
        work_id: 'accepted-work',
        reference: accepted,
      }],
    };
    const firstSession = render(
      <DiagramPanel versionId={versionId} projectId={projectId} delivery={delivery} />
    );
    expect(await screen.findByTestId('mock-diagram-view')).toHaveTextContent('system_overview');
    firstSession.unmount();

    render(
      <DiagramPanel versionId={versionId} projectId={projectId} delivery={delivery} />
    );
    expect(await screen.findByTestId('mock-diagram-view')).toHaveTextContent('system_overview');
    expect(diagramService.getDiagramSummary).toHaveBeenCalledTimes(2);
    expect(diagramService.exportDiagramJson).toHaveBeenCalledTimes(2);
    expect(diagramService.exportDiagramJson).toHaveBeenLastCalledWith(
      versionId,
      'system_overview',
      accepted.generation_id,
      expect.objectContaining({ projectId })
    );
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    expect(diagramService.getLocalSpec).not.toHaveBeenCalled();
  });

  it('shows safe failure reason and authorized retry action for failed diagram', async () => {
    diagramService.getDiagramSummary.mockResolvedValue({
      template: 'system_overview',
      availability: 'FAILED',
      reason: 'retryable_exhausted',
      reference: null,
    });
    const onRetry = vi.fn().mockResolvedValue({});
    const failedItem = {
      template: 'system_overview',
      state: 'FAILED',
      reason: 'retryable_exhausted',
      retry_allowed: true,
      work_id: 'w1',
    };

    const { rerender } = render(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        delivery={{ diagrams: [failedItem] }}
        onRetry={onRetry}
        userRole="VIEWER"
      />
    );
    expect(await screen.findByText(/System Overview Failed/i)).toBeInTheDocument();
    expect(screen.getByText(/retryable exhausted/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Retry Generation/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Retry Loading/i })).not.toBeInTheDocument();

    rerender(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        delivery={{ diagrams: [failedItem] }}
        onRetry={onRetry}
        userRole="OWNER"
      />
    );
    const retryBtn = await screen.findByRole('button', { name: /Retry Generation/i });
    fireEvent.click(retryBtn);
    expect(onRetry).toHaveBeenCalledWith(failedItem);
  });

  it('does not mount LocalDiagram while delivery status is still loading', async () => {
    diagramService.getDiagramSummary.mockResolvedValue({
      template: 'system_overview',
      availability: 'NOT_SCHEDULED',
      reference: null,
    });

    render(
      <DiagramPanel
        versionId={versionId}
        projectId={projectId}
        delivery={null}
        deliveryLoading={true}
      />
    );

    expect(await screen.findByText(/Diagram not scheduled/i)).toBeInTheDocument();
    expect(screen.queryByText(/Generating diagram\.\.\./i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Local interactive diagram/i)).not.toBeInTheDocument();
  });
});
