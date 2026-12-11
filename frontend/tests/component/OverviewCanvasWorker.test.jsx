import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { OverviewCanvas } from '../../src/components/intelligence/OverviewCanvas.jsx';

vi.mock('@xyflow/react', () => ({
  ReactFlow: () => <div>Diagram rendered</div>,
  ReactFlowProvider: ({ children }) => <div>{children}</div>,
  Controls: () => null,
  MarkerType: { ArrowClosed: 'arrow' },
  BaseEdge: () => null,
  useNodesInitialized: () => false,
  useReactFlow: () => ({}),
}));

describe('overview layout worker', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('lays out off the main thread and terminates obsolete work', () => {
    const workers = [];
    class WorkerStub {
      constructor() { this.terminate = vi.fn(); this.postMessage = vi.fn(); workers.push(this); }
    }
    vi.stubGlobal('Worker', WorkerStub);
    const spec = { template: 'system_overview', groups: [], nodes: [{ id: 'n', kind: 'database', name: 'Store', entity: { id: 'n' } }], edges: [] };
    const view = render(<OverviewCanvas spec={spec} />);
    expect(workers[0].postMessage).toHaveBeenCalledWith(expect.objectContaining({ children: [expect.objectContaining({ id: 'n' })] }));
    act(() => workers[0].onmessage({ data: { result: { children: [{ id: 'n', x: 0, y: 0 }], edges: [] } } }));
    expect(screen.getByText('Diagram rendered')).toBeInTheDocument();
    view.unmount();
    expect(workers[0].terminate).toHaveBeenCalledOnce();
  });

  it('shows a failure state when layout fails', () => {
    let worker;
    class WorkerStub {
      constructor() { worker = this; }
      terminate() {}
      postMessage() {}
    }
    vi.stubGlobal('Worker', WorkerStub);
    const spec = { template: 'system_overview', groups: [], nodes: [{ id: 'n', kind: 'database', name: 'Store', entity: { id: 'n' } }], edges: [] };
    render(<OverviewCanvas spec={spec} />);
    act(() => worker.onerror());
    expect(screen.getByRole('alert')).toHaveTextContent('layout could not be generated');
  });
});
