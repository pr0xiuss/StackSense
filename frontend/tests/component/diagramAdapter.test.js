import { describe, it, expect } from 'vitest';
import { diagramFixture, templates } from '../diagramFixtures.js';
import { toReactFlow } from '../../src/services/diagramAdapter.js';
describe('pure supplied-geometry adapter', () => {
  for (const template of templates) it(`maps ${template} without moving inputs`, () => {
    const value = diagramFixture(template), before = JSON.stringify(value);
    const result = toReactFlow(value.spec, value.layout);
    expect(result.nodes).toHaveLength(value.spec.nodes.length + value.spec.groups.length);
    expect(result.edges.map(e => e.id)).toEqual(value.spec.edges.map(e => e.id));
    expect(result.edges.every(e => e.zIndex === 1)).toBe(true);
    expect(result.nodes.every(n => n.zIndex === (n.type === 'diagramGroup' ? (n.parentId ? 0 : -1) : 2))).toBe(true);
    const boxes = new Map([...value.layout.nodes, ...value.layout.groups].map(n => [n.id, n.box]));
    for (const node of result.nodes) {
      const parent = boxes.get(node.parentId) || { x: 0, y: 0 };
      expect(node.position.x).toBe((boxes.get(node.id).x - parent.x) / 1000);
      expect(node.position.y).toBe((boxes.get(node.id).y - parent.y) / 1000);
      expect(node.draggable).toBe(false);
    }
    expect(JSON.stringify(value)).toBe(before);
  });
  it('collapse hides descendants without synthetic edges or changing canonical refs', () => {
    const value = diagramFixture('component_architecture');
    const group = value.spec.groups.find(g => g.visible_member_ids.length);
    if (!group) throw new Error('fixture must have a real group');
    const result = toReactFlow(value.spec, value.layout, { collapsed_groups: [group.id] });
    expect(result.nodes.some(n => n.hidden)).toBe(true);
    expect(result.edges).toHaveLength(value.spec.edges.length);
  });
  it('renders saved presentation routes and retains their canonical member records', () => {
    const value = diagramFixture('data_flow');
    const original = value.spec.edges[0];
    const visualId = `dpe:${'f'.repeat(64)}`;
    value.layout.presentation = {
      edges: [{
        id: visualId,
        source_visual_id: original.source_visual_id,
        target_visual_id: original.target_visual_id,
        kind: original.members[0].kind,
        direction: 'canonical',
        members: original.members.map(member => member.relationship),
        label: 'enqueues task',
        statuses: [{ status: original.members[0].status, count: original.members.length }],
        mixed_status: false,
      }],
    };
    value.layout.routes = value.layout.routes.map(route => ({ ...route, edge_id: visualId }));
    const result = toReactFlow(value.spec, value.layout);
    expect(result.edges).toHaveLength(1);
    expect(result.edges[0].id).toBe(visualId);
    expect(result.edges[0].data.route.edge_id).toBe(visualId);
    expect(result.edges[0].data.item.canonicalMembers).toEqual(original.members);
  });
});
