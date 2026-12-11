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
  OverviewCanvas: ({ spec, onSelect, onSelectGroup, onShowDetails }) => <div data-testid="local-canvas">{spec.template}<button onClick={() => onSelect(spec.nodes[0].entity)}>Select local node</button><button onClick={() => onSelectGroup({ label: 'Services', boundary: 'Application', members: Array.from({ length: 25 }, (_, i) => ({ ...spec.nodes[0], id: `member-${i}` })) })}>Select group</button><button onClick={onShowDetails}>Open boundary</button></div>,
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
    expect(diagramService.getLocalSpec).toHaveBeenCalledWith(versionId, 'system_overview', expect.objectContaining({ projectId }));
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    expect(screen.getByText(/not a published artifact/i)).toBeInTheDocument();
    expect(diagramService.exportDiagramJson).not.toHaveBeenCalled();
  });

  it('navigates large scoped groups without silently discarding members', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Select group' }));
    fireEvent.click(screen.getByRole('button', { name: 'Explore group', exact: true }));
    expect(screen.getByText(/Page 1 of 2 · 25 members/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Next', exact: true }));
    expect(screen.getByText(/Page 2 of 2 · 25 members/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next', exact: true })).toBeDisabled();
  });

  it('loads the full layout only on demand and rejects a changed spec', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({ template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null });
    diagramService.getLocalPreview.mockImplementationOnce(async () => {
      const result = diagramFixture();
      return { mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...result, spec: { ...result.spec, semantic_digest: 'changed' } };
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    await screen.findByTestId('local-canvas');
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Full diagram' }));
    expect(await screen.findByText(/Diagram changed during generation/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Full diagram' })).toHaveAttribute('aria-pressed', 'false');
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
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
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
    diagramService.getLocalSpec.mockResolvedValueOnce({ mode: 'local_unpublished', spec: fixture.spec })
      .mockResolvedValueOnce({ mode: 'local_unpublished', spec: scoped.spec });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Select local node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Explore this entity' }));
    const selector = await screen.findByLabelText('Inspect in this view');
    expect(screen.getByRole('option', { name: /Scoped only/ })).toBeInTheDocument();
    fireEvent.change(selector, { target: { value: 'scoped-node' } });
    expect(screen.getByText(/bounded one-hop view/)).toBeInTheDocument();
    expect(diagramService.getLocalPreview).not.toHaveBeenCalled();
  });

  it('explains an empty local diagram instead of rendering a blank canvas', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'NOT_SCHEDULED', reference: null,
    });
    diagramService.getLocalSpec.mockImplementationOnce(async () => {
      const result = diagramFixture();
      return { mode: 'local_unpublished', svg_base64: 'PHN2Zz4=', ...result, spec: { ...result.spec, nodes: [], groups: [], edges: [] } };
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByText('No elements available for this diagram')).toBeInTheDocument();
    expect(screen.getByText(/Check the canonical model and analysis diagnostics/)).toBeInTheDocument();
    expect(screen.queryByTestId('local-canvas')).not.toBeInTheDocument();
  });

  it('does not equate missing data-flow evidence with absence of data movement', async () => {
    diagramService.getDiagramSummary.mockImplementation(async (_version, template) => ({ template, availability: 'NOT_SCHEDULED', reference: null }));
    diagramService.getLocalSpec.mockImplementation(async (_version, template) => {
      const result = diagramFixture(template);
      return { mode: 'local_unpublished', spec: { ...result.spec, nodes: [], groups: [], edges: [] } };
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

  it('starts local generation if the published status request times out', async () => {
    const error = Object.assign(new Error('Upstream request timed out.'), { status: 504 });
    diagramService.getDiagramSummary.mockRejectedValueOnce(error);
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByTestId('local-canvas')).toHaveTextContent('system_overview');
    expect(diagramService.getLocalSpec).toHaveBeenCalledWith(versionId, 'system_overview', expect.objectContaining({ projectId }));
  });

  it('shows the canonical preview when diagram storage is unavailable', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'UNAVAILABLE',
      reason: 'diagram_store_unavailable', reference: null,
    });
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    expect(await screen.findByTestId('local-canvas')).toHaveTextContent('system_overview');
    expect(diagramService.exportDiagramJson).not.toHaveBeenCalled();
  });

  it('generates the selected template locally when storage is unavailable', async () => {
    diagramService.getDiagramSummary.mockImplementation(async (_id, template) => ({
      template, availability: 'UNAVAILABLE', reason: 'diagram_store_unavailable', reference: null,
    }));
    render(<DiagramPanel versionId={versionId} projectId={projectId} />);
    await screen.findByTestId('local-canvas');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search' }), { target: { value: fixture.spec.nodes[0].name } });
    expect(screen.getByRole('option', { name: new RegExp(fixture.spec.nodes[0].name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Download full SVG' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Download full JSON' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Select local node' }));
    expect(screen.getByLabelText('Selected element')).toHaveTextContent(fixture.spec.nodes[0].name);
    fireEvent.click(screen.getByRole('tab', { name: /Dependency Map/i }));
    await waitFor(() => expect(screen.getByTestId('local-canvas')).toHaveTextContent('dependency_map'));
    expect(diagramService.getLocalSpec).toHaveBeenCalledWith(versionId, 'dependency_map', expect.objectContaining({ projectId }));
    fireEvent.click(screen.getByRole('tab', { name: /System Overview/i }));
    await waitFor(() => expect(screen.getByTestId('local-canvas')).toHaveTextContent('system_overview'));
    expect(diagramService.getLocalSpec).toHaveBeenCalledTimes(2);
  });

  it('downloads the local JSON without claiming a published generation', async () => {
    diagramService.getDiagramSummary.mockResolvedValueOnce({
      template: 'system_overview', availability: 'UNAVAILABLE', reason: 'diagram_store_unavailable', reference: null,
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
});
