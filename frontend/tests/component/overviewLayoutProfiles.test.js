import { describe, expect, it } from 'vitest';
import { overviewLayoutProfile } from '../../src/services/overviewLayoutProfiles.js';
import ELK from 'elkjs/lib/elk.bundled.js';

describe('local visual layout profiles', () => {
  it('keeps hierarchical diagrams vertical and flows horizontal', () => {
    expect(overviewLayoutProfile('system_overview')['elk.direction']).toBe('DOWN');
    expect(overviewLayoutProfile('component_architecture')['elk.direction']).toBe('DOWN');
    expect(overviewLayoutProfile('dependency_map')['elk.algorithm']).toBe('stress');
    expect(overviewLayoutProfile('data_flow')['elk.direction']).toBe('RIGHT');
    expect(overviewLayoutProfile('component_architecture')).not.toEqual(overviewLayoutProfile('system_overview'));
    expect(overviewLayoutProfile('dependency_map')).not.toEqual(overviewLayoutProfile('data_flow'));
  });

  it('routes an actual stress-based network with canonical directed endpoints', async () => {
    const graph = { id: 'test', layoutOptions: overviewLayoutProfile('dependency_map'),
      children: ['a', 'b', 'c'].map(id => ({ id, width: 190, height: 76 })),
      edges: [{ id: 'ab', sources: ['a'], targets: ['b'] }, { id: 'ac', sources: ['a'], targets: ['c'] }] };
    const layout = await new ELK().layout(graph);
    expect(layout.children).toHaveLength(3);
    expect(layout.edges.map(edge => [edge.sources[0], edge.targets[0]])).toEqual([['a', 'b'], ['a', 'c']]);
    expect(layout.edges.every(edge => edge.sections?.length)).toBe(true);
  });

  it('keeps a representative dependency hub readable without node overlaps', async () => {
    const graph = { id: 'hub', layoutOptions: overviewLayoutProfile('dependency_map'),
      children: Array.from({ length: 7 }, (_, index) => ({ id: String(index), width: 190, height: 76 })),
      edges: Array.from({ length: 6 }, (_, index) => ({ id: `e${index}`, sources: ['0'], targets: [String(index + 1)] })) };
    const { children } = await new ELK().layout(graph);
    for (let i = 0; i < children.length; i += 1) for (let j = i + 1; j < children.length; j += 1) {
      const a = children[i], b = children[j];
      const overlaps = a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
      expect(overlaps).toBe(false);
    }
  });

  it('uses real compound layout to keep unrelated nodes outside a boundary', async () => {
    const graph = { id: 'overview', layoutOptions: { ...overviewLayoutProfile('system_overview'), 'elk.hierarchyHandling': 'INCLUDE_CHILDREN' },
      children: [{ id: 'outside', width: 190, height: 76 }, { id: 'boundary', children: [{ id: 'inside', width: 190, height: 76 }] }],
      edges: [{ id: 'connection', sources: ['inside'], targets: ['outside'] }] };
    const result = await new ELK().layout(graph);
    const boundary = result.children.find(node => node.id === 'boundary');
    expect(boundary.children.map(node => node.id)).toEqual(['inside']);
    expect(result.children.find(node => node.id === 'outside')).toBeDefined();
    expect(result.edges[0].sections.length).toBeGreaterThan(0);
  });
});
