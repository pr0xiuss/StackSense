import { describe, expect, it } from 'vitest';
import ELK from 'elkjs/lib/elk.bundled.js';
import { packDisconnected } from '../../src/workers/packDisconnected.js';

describe('disconnected overview packing', () => {
  it('packs real compound and independent ELK components without changing directed routes', async () => {
    const graph = await new ELK().layout({
      id: 'overview',
      layoutOptions: { 'elk.algorithm': 'layered', 'elk.direction': 'DOWN', 'elk.hierarchyHandling': 'INCLUDE_CHILDREN' },
      children: [
        { id: 'app', children: [{ id: 'a', width: 190, height: 76 }, { id: 'b', width: 190, height: 76 }] },
        ...Array.from({ length: 6 }, (_, index) => ({ id: `n${index}`, width: 190, height: 76 })),
      ],
      edges: [{ id: 'ab', sources: ['a'], targets: ['b'] }],
    });
    const originalWidth = graph.width;
    const edge = graph.edges[0];
    const relativeRoute = JSON.stringify(edge.sections);
    const app = graph.children.find(item => item.id === 'app');
    const relativeChildren = JSON.stringify(app.children);
    const result = packDisconnected(graph);
    expect(result.width).toBeLessThan(originalWidth);
    expect(JSON.stringify(app.children)).toBe(relativeChildren);
    expect(JSON.stringify(edge.sections)).toBe(relativeRoute);
    expect(edge.sources).toEqual(['a']);
    expect(edge.targets).toEqual(['b']);
    for (const [index, a] of result.children.entries()) for (const b of result.children.slice(index + 1)) {
      expect(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y).toBe(true);
    }
  });

  it('moves root-level routes with both endpoints and leaves unknown graphs unchanged', () => {
    const graph = { id: 'root', children: [{ id: 'a', x: 400, y: 0, width: 50, height: 50 }, { id: 'b', x: 500, y: 0, width: 50, height: 50 }, { id: 'c', x: 800, y: 0, width: 50, height: 50 }], edges: [{ id: 'ab', sources: ['a'], targets: ['b'], sections: [{ startPoint: { x: 450, y: 25 }, endPoint: { x: 500, y: 25 } }] }] };
    const result = packDisconnected(graph);
    expect(result.edges[0].sections[0].startPoint.x - result.children[0].x).toBe(50);
    expect(result.edges[0].sections[0].endPoint.x - result.children[1].x).toBe(0);
    const unknown = { ...graph, edges: [{ sources: ['a'], targets: ['missing'] }] };
    expect(packDisconnected(unknown)).toBe(unknown);
  });

  it('keeps connected compound boundaries together without changing their edge geometry', () => {
    const graph = {
      id: 'root',
      children: [
        { id: 'left', x: 200, y: 100, width: 120, height: 120, children: [{ id: 'a', x: 10, y: 10 }] },
        { id: 'right', x: 500, y: 100, width: 120, height: 120, children: [{ id: 'b', x: 10, y: 10 }] },
        { id: 'isolated', x: 900, y: 100, width: 120, height: 120 },
      ],
      edges: [{ id: 'a-b', sources: ['a'], targets: ['b'], container: 'root', sections: [{ startPoint: { x: 250, y: 150 }, endPoint: { x: 550, y: 150 } }] }],
    };
    const result = packDisconnected(graph);
    const [left, right] = result.children;
    const [section] = result.edges[0].sections;
    expect(right.x - left.x).toBe(300);
    expect(section.startPoint.x - left.x).toBe(50);
    expect(section.endPoint.x - right.x).toBe(50);
    expect(left.children[0].x).toBe(10);
    expect(right.children[0].x).toBe(10);
  });
});
