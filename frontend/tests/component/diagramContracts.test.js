import { webcrypto } from 'node:crypto';
import { describe, it, expect, vi, beforeAll } from 'vitest';
import { diagramFixture, templates } from '../diagramFixtures.js';
import { validatePreparedDiagram, validateDiagramSpec, validateLayoutSpec, validateDescriptor, diagramDigest, canonicalJSON, sha256, presentationEdgeId } from '../../src/contracts/diagramContracts.js';
beforeAll(() => vi.stubGlobal('crypto', webcrypto));
describe('C2 prepared contract and real ELK geometry', () => {
  for (const template of templates) it(`accepts and deeply freezes ${template}`, async () => {
    const data = diagramFixture(template);
    const result = await validatePreparedDiagram(data);
    expect(result.spec.template).toBe(template);
    expect(Object.isFrozen(result.layout.glyphs[0].commands[0])).toBe(true);
    expect(result.layout.nodes.length).toBeGreaterThan(0);
  });
  it('rejects modified semantic payload, schema and unknown fields', async () => {
    for (const change of [s => { s.nodes[0].name += 'forged'; }, s => { s.diagram_schema_version = '2.0.0'; }, s => { s.extra = true; }]) {
      const data = diagramFixture(); change(data.spec);
      await expect(validateDiagramSpec(data.spec)).rejects.toThrow('diagram_integrity_error');
    }
  });
  it('freezes mutable children even if the host already froze the root', async () => {
    const data=diagramFixture(); Object.freeze(data.spec);
    await validatePreparedDiagram(data);
    expect(Object.isFrozen(data.spec.nodes[0].entity)).toBe(true);
    expect(()=>{data.spec.nodes[0].entity.logical_id='changed';}).toThrow();
  });
  it('canonicalizes presentation status summaries in status order', async () => {
    const value = { statuses: [{ status: 'compatible', count: 12 }, { status: 'conflicting', count: 1 }] };
    const expected = await sha256(canonicalJSON(['test', '1.0.0', { statuses: [{ status: 'compatible', count: 12 }, { status: 'conflicting', count: 1 }] }]));
    expect(await diagramDigest('test', value)).toBe(expected);
  });
  it('accepts the fingerprinted v10 compact overview presentation', async () => {
    const data = diagramFixture();
    const ids = new Map();
    data.layout.presentation = {
      version: '10.0.0', diagram_id: data.spec.diagram_id,
      semantic_digest: data.spec.semantic_digest, edges: [], hidden_relationships: [],
    };
    for (const edge of data.spec.edges) {
      const counts = new Map();
      for (const member of edge.members) counts.set(member.status, (counts.get(member.status) || 0) + 1);
      const statuses = [...counts].sort(([a], [b]) => a.localeCompare(b)).map(([status, count]) => ({ status, count }));
      const item = {
        source_visual_id: edge.source_visual_id, target_visual_id: edge.target_visual_id,
        kind: edge.members[0].kind, direction: 'canonical',
        members: edge.members.map(member => member.relationship), label: edge.label,
        statuses, mixed_status: statuses.length > 1,
      };
      item.id = await presentationEdgeId(data.spec.diagram_id, item);
      ids.set(edge.id, item.id);
      data.layout.presentation.edges.push(item);
    }
    data.layout.layout_schema_version = '1.1.0';
    data.layout.presentation.hidden_relationships = [];
    data.layout.routes = data.layout.routes.map(route => ({ ...route, edge_id: ids.get(route.edge_id) }));
    data.layout.labels = data.layout.labels.map(label => ({ ...label, owner_id: ids.get(label.owner_id) || label.owner_id }));
    const { presentation_digest, ...presentationPayload } = data.layout.presentation;
    data.layout.presentation.presentation_digest = await diagramDigest('ss.diagram.presentation', presentationPayload);
    const { layout_digest, ...layoutPayload } = data.layout;
    data.layout.layout_digest = await diagramDigest('ss.diagram.layout', layoutPayload);
    await expect(validateLayoutSpec(data.layout, data.spec)).resolves.toBeDefined();
  });
  it('builds presentation edge IDs with the C2 dpe prefix', async () => {
    const edge = { source_visual_id: 'dg:' + 'a'.repeat(64), target_visual_id: 'dn:' + 'b'.repeat(64), kind: 'calls', direction: 'canonical', statuses: [{ status: 'supported', count: 1 }], members: [{ record_type: 'relationship', id: '00000000-0000-4000-8000-000000000001', logical_id: 'architecture://test/relationship/one' }] };
    await expect(presentationEdgeId('diagram://test', edge)).resolves.toMatch(/^dpe:[0-9a-f]{64}$/);
  });
  it('rejects layout/descriptor alterations and endpoint loss even with rehashed labels', async () => {
    const data = diagramFixture(); data.layout.nodes.pop();
    const { layout_digest, ...payload } = data.layout;
    data.layout.layout_digest = await diagramDigest('ss.diagram.layout', payload);
    await expect(validateLayoutSpec(data.layout, data.spec)).rejects.toThrow();
    const original = diagramFixture(); original.descriptor.reference.size_bytes++;
    await expect(validateDescriptor(original.descriptor, original.spec, original.layout)).rejects.toThrow();
  });
});
