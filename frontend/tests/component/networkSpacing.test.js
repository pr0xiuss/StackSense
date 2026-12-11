import { describe, expect, it } from 'vitest';
import { separateNetwork } from '../../src/workers/networkSpacing.js';

describe('dependency network spacing', () => {
  it('separates a dense network deterministically without losing any identity', () => {
    const input = { id: 'root', children: Array.from({ length: 60 }, (_, index) => ({ id: String(index), x: index % 3, y: index % 2, width: 190, height: 76 })), edges: [] };
    const result = separateNetwork(input);
    expect(result).toEqual(separateNetwork(input));
    expect(result.children).toHaveLength(input.children.length);
    for (let i = 0; i < result.children.length; i += 1) for (let j = i + 1; j < result.children.length; j += 1) {
      const a = result.children[i], b = result.children[j];
      expect(a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height).toBe(false);
    }
  });
  it('separates overlapping nodes and preserves directional edge identities', () => {
    const input = { id: 'overview', children: Array.from({ length: 18 }, (_, index) => ({ id: String(index), x: 0, y: 0, width: 190, height: 76 })),
      edges: [{ id: 'edge', sources: ['0'], targets: ['1'] }] };
    const result = separateNetwork(input);
    for (let i = 0; i < result.children.length; i += 1) for (let j = i + 1; j < result.children.length; j += 1) {
      const a = result.children[i], b = result.children[j];
      expect(a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height).toBe(false);
    }
    expect(result.edges[0]).toMatchObject({ id: 'edge', sources: ['0'], targets: ['1'] });
    expect(result.edges[0].sections).toHaveLength(1);
    expect(input.children[0].x).toBe(0);
  });
});
