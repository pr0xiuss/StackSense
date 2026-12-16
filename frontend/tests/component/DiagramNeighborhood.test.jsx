import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { diagramFixture } from '../diagramFixtures.js';
import { computeOneHopNeighborhood } from '../../src/services/diagramNeighborhood.js';
import { DiagramCanvas } from '../../src/components/diagrams/DiagramCanvas.jsx';
import { DiagramView } from '../../src/components/diagrams/DiagramView.jsx';

const control = vi.hoisted(() => ({
  nodes: [],
  edges: [],
  camera: { fitView: vi.fn(), setCenter: vi.fn() },
}));

vi.mock('@xyflow/react', () => ({
  ReactFlowProvider: ({ children }) => children,
  ReactFlow: ({ onInit, nodes, edges }) => {
    control.nodes = nodes;
    control.edges = edges;
    React.useEffect(() => {
      onInit?.();
    }, [onInit]);
    return <div data-testid="rf-mock" />;
  },
  Controls: () => null,
  Handle: () => null,
  Position: { Top: 'top', Bottom: 'bottom' },
  useReactFlow: () => control.camera,
}));

function makeDependencyFixture() {
  const base = diagramFixture();
  const n0 = base.spec.nodes[0];
  const n1 = { ...n0, id: `dn:${'1'.repeat(64)}`, name: 'ServiceA', display_name: 'ServiceA', entity: { ...n0.entity, id: '11111111-1111-1111-1111-111111111111', logical_id: `${n0.entity.logical_id}/a` } };
  const n2 = { ...n0, id: `dn:${'2'.repeat(64)}`, name: 'PostgresDB', display_name: 'PostgresDB', kind: 'database', category: 'persistence', entity: { ...n0.entity, id: '22222222-2222-2222-2222-222222222222', logical_id: `${n0.entity.logical_id}/db` } };
  const n3 = { ...n0, id: `dn:${'3'.repeat(64)}`, name: 'Unrelated', display_name: 'Unrelated', entity: { ...n0.entity, id: '33333333-3333-3333-3333-333333333333', logical_id: `${n0.entity.logical_id}/u` } };
  const n4 = { ...n0, id: `dn:${'4'.repeat(64)}`, name: 'Isolated', display_name: 'Isolated', entity: { ...n0.entity, id: '44444444-4444-4444-4444-444444444444', logical_id: `${n0.entity.logical_id}/i` } };

  const e0 = base.spec.edges[0] || {
    id: `de:${'a'.repeat(64)}`,
    kind: 'persists_to',
    source_visual_id: n1.id,
    target_visual_id: n2.id,
    label: 'writes data',
    status: 'confirmed',
    direction: 'outgoing',
    members: [],
  };
  const edge12 = {
    ...e0,
    id: `de:${'a'.repeat(64)}`,
    source_visual_id: n1.id,
    target_visual_id: n2.id,
    members: [
      {
        relationship: { id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', logical_id: `${n0.entity.logical_id}/rel1`, record_type: 'relationship' },
        source: n1.entity,
        target: n2.entity,
        kind: 'persists_to',
        status: 'confirmed',
        evidence: [],
      },
    ],
  };

  const spec = {
    ...base.spec,
    template: 'dependency_map',
    groups: [],
    nodes: [n1, n2, n3, n4],
    edges: [edge12],
  };
  const layout = {
    ...base.layout,
    template: 'dependency_map',
    groups: [],
    nodes: [n1, n2, n3, n4].map((n, idx) => ({
      id: n.id,
      box: { x: idx * 250000, y: 0, width: 190000, height: 76000 },
    })),
    routes: [
      {
        edge_id: edge12.id,
        sections: [{ start: { x: 190000, y: 38000 }, bends: [], end: { x: 250000, y: 38000 } }],
      },
    ],
    labels: [],
    ports: [],
    presentation: null,
  };
  return {
    ...base,
    spec,
    layout,
    descriptor: {
      ...base.descriptor,
      reference: {
        ...base.descriptor.reference,
        binding: {
          ...base.descriptor.reference.binding,
          slot: { ...base.descriptor.reference.binding.slot, template: 'dependency_map' },
        },
      },
    },
  };
}

describe('Dependency Map 1-hop neighborhood highlighting', () => {
  it('computes exact 1-hop neighbors and connected edges without transitive bleed', () => {
    const dep = makeDependencyFixture();
    const nb = computeOneHopNeighborhood(dep.spec, dep.layout, {
      selectedRef: dep.spec.nodes[0].entity,
    });
    expect(nb.selectedVisualIds).toEqual(new Set([dep.spec.nodes[0].id]));
    expect(nb.neighborVisualIds).toEqual(new Set([dep.spec.nodes[0].id, dep.spec.nodes[1].id]));
    expect(nb.connectedEdgeIds).toEqual(new Set([dep.spec.edges[0].id]));
  });

  it('handles isolated nodes cleanly with 0 connected edges', () => {
    const dep = makeDependencyFixture();
    const nb = computeOneHopNeighborhood(dep.spec, dep.layout, {
      selectedRef: dep.spec.nodes[3].entity,
    });
    expect(nb.selectedVisualIds).toEqual(new Set([dep.spec.nodes[3].id]));
    expect(nb.neighborVisualIds).toEqual(new Set([dep.spec.nodes[3].id]));
    expect(nb.connectedEdgeIds.size).toBe(0);
  });

  it('highlights selected + 1-hop neighbors and dims unrelated nodes/edges in DiagramCanvas', () => {
    const dep = makeDependencyFixture();
    const state = {
      base_generation_id: dep.descriptor.reference.generation_id,
      base_digest: dep.spec.semantic_digest,
      collapsed_groups: [],
      selected_ref: dep.spec.nodes[0].entity,
      neighborhood_active: true,
    };
    render(
      <DiagramCanvas
        spec={dep.spec}
        layout={dep.layout}
        viewState={state}
        onSelect={vi.fn()}
        onFocus={vi.fn()}
        onToggleGroup={vi.fn()}
      />
    );

    const byId = Object.fromEntries(control.nodes.map((n) => [n.id, n]));
    expect(byId[dep.spec.nodes[0].id].className).toContain('ss-nb-selected');
    expect(byId[dep.spec.nodes[1].id].className).toContain('ss-nb-neighbor');
    expect(byId[dep.spec.nodes[2].id].className).toContain('ss-nb-dimmed');
    expect(control.edges[0].style.opacity).toBe(1);
  });

  it('wires Focus neighborhood, Show All, and full Export without mutating artifact', async () => {
    const dep = diagramFixture('dependency_map');
    const onExport = vi.fn();
    render(
      <DiagramView
        prepared={dep}
        requestView={vi.fn()}
        requestMembers={vi.fn()}
        onExport={onExport}
        onError={vi.fn()}
      />
    );

    const focusBtn = await screen.findByRole('button', { name: 'Focus neighborhood' });
    expect(focusBtn).toBeDisabled();

    // Select first entity via structured list action
    fireEvent.click(screen.getByRole('tab', { name: 'Structured list' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Select' })[0]);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagram map' }));

    expect(focusBtn).not.toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('1-hop neighborhood');
    fireEvent.click(focusBtn);
    expect(focusBtn).toHaveAttribute('aria-pressed', 'true');

    // Full export remains intact
    fireEvent.click(screen.getByRole('button', { name: 'Export SVG' }));
    expect(onExport).toHaveBeenCalledWith('svg');

    // Show All clears focus & restores full graph
    const showAllBtn = screen.getByRole('button', { name: 'Show All' });
    fireEvent.click(showAllBtn);
    expect(focusBtn).toBeDisabled();
    expect(control.nodes.every((n) => !String(n.className || '').includes('ss-nb-dimmed'))).toBe(true);
  });
});
