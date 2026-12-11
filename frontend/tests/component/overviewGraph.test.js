import { describe, expect, it } from 'vitest';
import { buildGroupGraph, buildOverviewGraph, compoundOverviewGraph } from '../../src/services/overviewGraph.js';

describe('local system summary', () => {
  it('uses a recorded component container and retains its members and relationships', () => {
    const spec = { groups: [
      { id: 'app', label: 'App', container: { id: 'a' } },
      { id: 'feature', label: 'Billing', container: { id: 'f' }, parent_group_id: 'app' },
    ], nodes: [
      { id: 'app-node', kind: 'application', name: 'App', entity: { id: 'a' }, group_id: 'app' },
      { id: 'feature-node', kind: 'service', name: 'Billing', entity: { id: 'f' }, group_id: 'feature' },
      { id: 'child', kind: 'service', name: 'Payment', entity: { id: 's' }, group_id: 'feature' },
      { id: 'store', kind: 'database', name: 'Store', entity: { id: 'd' } },
    ], edges: [{ source_visual_id: 'child', target_visual_id: 'store', members: [{ relationship: { id: 'r' }, kind: 'persists_to' }] }] };
    const graph = buildOverviewGraph(spec, { includeDetails: true, structuralGroups: true });
    const group = graph.nodes.find(node => node.id === 'feature');
    expect(group.label).toBe('Billing');
    expect(group.ownerId).toBe('app');
    expect(group.members.map(node => node.id).sort()).toEqual(['child', 'feature-node']);
    expect(graph.edges[0].source_visual_id).toBe('feature');
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
    const expanded = buildGroupGraph(spec, group);
    expect(expanded.nodes.map(node => node.id).sort()).toEqual(['child', 'feature-node', 'store']);
    expect(expanded.edges.some(edge => edge.source_visual_id === 'child' && edge.target_visual_id === 'store')).toBe(true);
  });
  it('does not promote every recorded route container into the initial component view', () => {
    const graph = buildOverviewGraph({ groups: [
      { id: 'app', label: 'App', container: { id: 'a' } },
      { id: 'route', label: 'routes.js', container: { id: 'r' }, parent_group_id: 'app' },
    ], nodes: [
      { id: 'application', name: 'App', kind: 'application', entity: { id: 'a' } },
      { id: 'route-node', name: 'routes.js', kind: 'module', entity: { id: 'r' }, group_id: 'route' },
      { id: 'endpoint', name: '/x', kind: 'endpoint', entity: { id: 'e' }, group_id: 'route' },
    ], edges: [] }, { includeDetails: true, structuralGroups: true });
    expect(graph.nodes.some(node => node.id === 'route')).toBe(false);
    expect(graph.nodes.flatMap(node => node.members || []).map(node => node.id).sort()).toEqual(['endpoint', 'route-node']);
  });
  it('does not duplicate an application whose canonical node lacks group ownership', () => {
    const graph = buildOverviewGraph({ groups: [{ id: 'boundary', label: 'App', container: { id: 'app' } }], nodes: [
      { id: 'application-node', kind: 'application', name: 'App', entity: { id: 'app' } },
      { id: 'store', kind: 'database', name: 'Store', entity: { id: 'store' } },
    ], edges: [{ source_visual_id: 'application-node', target_visual_id: 'store', members: [{ relationship: { id: 'r' }, kind: 'uses' }] }] });
    expect(graph.nodes.map(node => node.id).sort()).toEqual(['boundary', 'store']);
    expect(graph.edges[0].source_visual_id).toBe('boundary');
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
  });
  it('keeps dependency-map controllers distinct instead of inventing a shared hub', () => {
    const member = id => ({ relationship: { id }, kind: 'depends_on', status: 'confirmed' });
    const source = { groups: [], nodes: [
      { id: 'c1', name: 'First', kind: 'controller', entity: { id: 'c1' } },
      { id: 'c2', name: 'Second', kind: 'controller', entity: { id: 'c2' } },
      { id: 'service', name: 'Service', kind: 'service', entity: { id: 'service' } },
    ], edges: [
      { source_visual_id: 'c1', target_visual_id: 'service', members: [member('r1')] },
      { source_visual_id: 'c2', target_visual_id: 'service', members: [member('r2')] },
    ] };
    const graph = buildOverviewGraph(source, { includeDetails: true, expandKinds: ['controller'] });
    expect(graph.nodes.filter(node => node.kind === 'controller').map(node => node.id)).toEqual(['c1', 'c2']);
    expect(graph.edges.map(edge => edge.members[0].relationship.id).sort()).toEqual(['r1', 'r2']);
    expect(graph.edges.map(edge => edge.source_visual_id).sort()).toEqual(['c1', 'c2']);
  });
  it('uses recorded application ownership for compound boundaries without duplicating canonical entities', () => {
    const graph = buildOverviewGraph({ groups: [{ id: 'app', label: 'App', container: { id: 'app-id' } }], nodes: [
      { id: 'application', kind: 'application', name: 'App', entity: { id: 'app-id' } },
      { id: 'service', group_id: 'app', kind: 'service', name: 'Service', entity: { id: 'service-id' } },
      { id: 'outside', kind: 'database', name: 'Store', entity: { id: 'outside-id' } },
    ], edges: [{ source_visual_id: 'app', target_visual_id: 'outside', members: [{ relationship: { id: 'relationship' }, kind: 'uses', status: 'confirmed' }] }] });
    const result = compoundOverviewGraph(graph);
    expect(result.compoundGroups).toHaveLength(1);
    expect(result.compoundGroups[0].entity.id).toBe('app-id');
    expect(result.compoundGroups[0].memberIds).toHaveLength(1);
    expect(result.nodes.some(node => node.id === 'app')).toBe(false);
    expect(result.edges[0].source_visual_id).toBe('compound:app');
    expect(result.edges[0].members[0].relationship.id).toBe('relationship');
    expect(result.nodes.find(node => node.id === 'outside').ownerId).toBeUndefined();
  });
  it('does not draw a misleading external-looking arrow between a container and its member', () => {
    const graph = { nodes: [{ id: 'app', kind: 'application boundary', label: 'App', entity: { id: 'a' } }, { id: 'member', ownerId: 'app' }], edges: [{ id: 'e', source_visual_id: 'app', target_visual_id: 'member', members: [{ relationship: { id: 'r' } }] }], hiddenMembers: 0 };
    const result = compoundOverviewGraph(graph);
    expect(result.edges).toEqual([]);
    expect(result.hiddenMembers).toBe(1);
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
  });
  it('aggregates only actual directional records and discloses hidden internal and endpoint records', () => {
    const member = (id, kind = 'depends_on') => ({ relationship: { id }, kind });
    const spec = {
      groups: [{ id: 'app', label: 'App', container: { id: 'app-entity' } }],
      nodes: [
        { id: 'a', group_id: 'app', kind: 'module' },
        { id: 'b', group_id: 'app', kind: 'module' },
        { id: 'db', kind: 'database', name: 'DB', entity: { id: 'db' } },
        { id: 'endpoint', kind: 'endpoint', name: '/x', entity: { id: 'endpoint' } },
      ],
      edges: [
        { source_visual_id: 'a', target_visual_id: 'db', members: [member('r1')] },
        { source_visual_id: 'b', target_visual_id: 'db', members: [member('r2')] },
        { source_visual_id: 'a', target_visual_id: 'b', members: [member('r3')] },
        { source_visual_id: 'endpoint', target_visual_id: 'db', members: [member('r4')] },
        { source_visual_id: 'db', target_visual_id: 'a', members: [member('r5')] },
      ],
    };
    const result = buildOverviewGraph(spec);
    expect(result.nodes.map(node => node.id).sort()).toEqual(['app', 'db']);
    expect(result.edges).toHaveLength(2);
    expect(result.edges.find(edge => edge.source_visual_id === 'app').members.map(m => m.relationship.id)).toEqual(['r1', 'r2']);
    expect(result.edges.find(edge => edge.source_visual_id === 'db').members[0].relationship.id).toBe('r5');
    expect(result.hiddenMembers).toBe(2);
  });
  it('retains services even when they have no visible connections', () => {
    const nodes = ['a', 'b', 'c'].map(id => ({ id, group_id: 'app', kind: 'service', name: id, entity: { id } }));
    const member = id => ({ relationship: { id }, kind: 'depends_on' });
    const graph = buildOverviewGraph({ groups: [{ id: 'app', label: 'App', container: { id: 'app' } }], nodes: [...nodes, { id: 'db', kind: 'database', name: 'DB', entity: { id: 'db' } }], edges: [
      { source_visual_id: 'a', target_visual_id: 'db', members: [member('1'), member('2')] },
      { source_visual_id: 'b', target_visual_id: 'db', members: [member('3')] },
    ] });
    expect(graph.nodes.filter(node => node.members).flatMap(node => node.members.map(member => member.id)).sort()).toEqual(['a', 'b', 'c']);
    expect(graph.edges.flatMap(edge => edge.members).map(item => item.relationship.id).sort()).toEqual(['1', '2', '3']);
  });
  it('groups recorded kinds without inferring responsibilities from names', () => {
    const graph = buildOverviewGraph({ groups: [{ id: 'app', label: 'Backend', container: { id: 'app' } }], nodes: [
      { id: 'auth', group_id: 'app', kind: 'service', name: 'Auth Service' },
      { id: 'token', group_id: 'app', kind: 'service', name: 'Token Service' },
      { id: 'worker', group_id: 'app', kind: 'worker', name: 'Analysis Worker' },
    ], edges: [] });
    expect(graph.nodes.find(node => node.label === 'Services').members.map(node => node.id)).toEqual(['auth', 'token']);
    expect(graph.nodes.find(node => node.label === 'Workers').members[0].id).toBe('worker');
    expect(graph.edges).toEqual([]);
  });
  it('keeps owned infrastructure visible and does not duplicate its application', () => {
    const graph = buildOverviewGraph({ groups: [{ id: 'g', label: 'App', container: { id: 'application' } }], nodes: [
      { id: 'application-node', group_id: 'g', kind: 'application', name: 'App', entity: { id: 'application' } },
      { id: 'store', group_id: 'g', kind: 'database', name: 'Store', entity: { id: 'store' } },
    ], edges: [] });
    expect(graph.nodes.map(node => node.id).sort()).toEqual(['g', 'store']);
  });
  it('represents endpoint-to-controller interactions without displaying every endpoint', () => {
    const graph = buildOverviewGraph({ groups: [{ id: 'app', label: 'App', container: { id: 'application' } }], nodes: [
      { id: 'route', group_id: 'app', name: 'Route', kind: 'endpoint', entity: { id: 'route' } },
      { id: 'handler', group_id: 'app', name: 'Handler', kind: 'controller', entity: { id: 'handler' } },
    ], edges: [{ source_visual_id: 'route', target_visual_id: 'handler', members: [{ relationship: { id: 'r' }, kind: 'routes_to' }] }] }, { includeDetails: true });
    expect(graph.nodes.filter(node => node.members)).toHaveLength(2);
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
  });
  it('keeps separate owners separate for arbitrary application and service names', () => {
    const graph = buildOverviewGraph({ groups: [
      { id: 'one', label: 'First', container: { id: 'first' } },
      { id: 'two', label: 'Second', container: { id: 'second' } },
    ], nodes: [
      { id: 'a', group_id: 'one', kind: 'service', name: 'Token Orchard' },
      { id: 'b', group_id: 'two', kind: 'service', name: 'Token Orchard' },
    ], edges: [] });
    const groups = graph.nodes.filter(node => node.members);
    expect(groups).toHaveLength(2);
    expect(groups.map(group => group.members[0].id).sort()).toEqual(['a', 'b']);
  });
  it('scopes expansion to original members and keeps only recorded internal edges', () => {
    const nodes = ['a', 'b'].map(id => ({ id, name: id, kind: 'service', entity: { id } }));
    const member = id => ({ relationship: { id }, kind: 'depends_on' });
    const graph = buildGroupGraph({ edges: [
      { source_visual_id: 'a', target_visual_id: 'b', members: [member('internal')] },
      { source_visual_id: 'b', target_visual_id: 'outside', members: [member('external')] },
    ] }, { members: nodes });
    expect(graph.nodes.map(node => node.entity.id)).toEqual(['a', 'b']);
    expect(graph.edges[0].members[0].relationship.id).toBe('internal');
    expect(graph.hiddenMembers).toBe(1);
  });
  it('keeps implementation members accessible for a rootless dependency diagram', () => {
    const graph = buildOverviewGraph({ groups: [], nodes: [
      { id: 'a', name: 'Alpha', kind: 'module', entity: { id: 'a' } },
      { id: 'b', name: 'Beta', kind: 'module', entity: { id: 'b' } },
      { id: 'c', name: 'Dependency', kind: 'library', entity: { id: 'c' } },
    ], edges: [
      { source_visual_id: 'a', target_visual_id: 'c', members: [{ relationship: { id: 'r' }, kind: 'depends_on' }] },
    ] }, { includeDetails: true });
    expect(graph.nodes.flatMap(node => node.members || []).map(node => node.id).sort()).toEqual(['a', 'b', 'c']);
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
    expect(graph.nodes.every(node => node.boundary === 'No recorded application boundary')).toBe(true);
  });
  it('does not promote a controller container to an application boundary', () => {
    const graph = buildOverviewGraph({ groups: [
      { id: 'controller-group', label: 'Controller', container: { id: 'controller' } },
    ], nodes: [
      { id: 'controller-node', name: 'Controller', kind: 'controller', entity: { id: 'controller' } },
      { id: 'endpoint', name: 'Endpoint', kind: 'endpoint', group_id: 'controller-group', entity: { id: 'endpoint' } },
    ], edges: [] }, { includeDetails: true });
    expect(graph.nodes.some(node => node.id === 'controller-group')).toBe(false);
    expect(graph.nodes.flatMap(node => node.members || []).map(node => node.id).sort()).toEqual(['controller-node', 'endpoint']);
  });
  it('maps a relationship addressing a non-application container to its actual entity group', () => {
    const graph = buildOverviewGraph({ groups: [
      { id: 'g', label: 'Handler', container: { id: 'handler' } },
    ], nodes: [
      { id: 'controller', name: 'Handler', kind: 'controller', entity: { id: 'handler' } },
      { id: 'db', name: 'Store', kind: 'database', entity: { id: 'db' } },
    ], edges: [{ source_visual_id: 'g', target_visual_id: 'db', members: [{ relationship: { id: 'r' }, kind: 'uses' }] }] }, { includeDetails: true });
    expect(graph.edges).toHaveLength(1);
    expect(graph.edges[0].members[0].relationship.id).toBe('r');
  });
  it('does not merge conflicting and confirmed relationship records', () => {
    const nodes = ['a', 'b'].map(id => ({ id, name: id, kind: 'service', entity: { id } }));
    const graph = buildGroupGraph({ edges: [{ source_visual_id: 'a', target_visual_id: 'b', members: [
      { relationship: { id: 'r1' }, kind: 'depends_on', status: 'confirmed' },
      { relationship: { id: 'r2' }, kind: 'depends_on', status: 'conflicting' },
    ] }] }, { members: nodes });
    expect(graph.edges).toHaveLength(2);
    expect(graph.edges.flatMap(edge => edge.members).map(member => member.relationship.id)).toEqual(['r1', 'r2']);
  });
  it('preserves external infrastructure targets and original records during group expansion', () => {
    const memberNode = { id: 'svc', name: 'Auth Service', kind: 'service', entity: { id: 'e-svc' } };
    const dbNode = { id: 'db', name: 'MongoDB', kind: 'database', entity: { id: 'e-db' } };
    const spec = {
      nodes: [memberNode, dbNode],
      groups: [{ id: 'app-express', label: 'express application', container: { id: 'e-app' } }],
      edges: [
        { source_visual_id: 'svc', target_visual_id: 'db', members: [{ relationship: { id: 'rel-1' }, kind: 'depends_on', status: 'inferred' }] },
      ],
    };
    const expanded = buildGroupGraph(spec, { id: 'g-services', ownerId: 'app-express', members: [memberNode] });
    expect(expanded.nodes.map(n => n.id)).toEqual(['svc', 'db']);
    expect(expanded.nodes.find(n => n.id === 'db')?.isExternalContext).toBe(true);
    expect(expanded.edges).toHaveLength(1);
    expect(expanded.edges[0].members[0].relationship.id).toBe('rel-1');
  });
  it('projects multiple modules and direct app edges to one novel infrastructure target into a single overview edge', () => {
    const flatSpec = {
      groups: [
        { id: 'app-a', label: 'Ingress App', container: { id: 'e-app' } },
        { id: 'grp-svc', label: 'Services', parent_group_id: 'app-a' },
      ],
      nodes: [
        { id: 'n-app', name: 'Ingress App', kind: 'application', group_id: 'app-a', entity: { id: 'e-app' } },
        { id: 'm1', name: 'Ingestor', kind: 'module', group_id: 'grp-svc', entity: { id: 'e-m1' } },
        { id: 'm2', name: 'Indexer', kind: 'module', group_id: 'grp-svc', entity: { id: 'e-m2' } },
        { id: 'm3', name: 'Reporter', kind: 'module', group_id: 'grp-svc', entity: { id: 'e-m3' } },
        { id: 'infra', name: 'ClickHouseCluster', kind: 'database', entity: { id: 'e-ch' } },
      ],
      edges: [
        { source_visual_id: 'n-app', target_visual_id: 'infra', members: [{ relationship: { id: 'r-app' }, kind: 'depends_on', status: 'confirmed' }] },
        { source_visual_id: 'm1', target_visual_id: 'infra', members: [{ relationship: { id: 'r-m1' }, kind: 'depends_on', status: 'confirmed' }] },
        { source_visual_id: 'm2', target_visual_id: 'infra', members: [{ relationship: { id: 'r-m2' }, kind: 'depends_on', status: 'confirmed' }] },
        { source_visual_id: 'm3', target_visual_id: 'infra', members: [{ relationship: { id: 'r-m3' }, kind: 'depends_on', status: 'confirmed' }] },
      ],
    };
    const overview = buildOverviewGraph(flatSpec);
    expect(overview.edges).toHaveLength(1);
    expect(overview.edges[0].members.map(m => m.relationship.id).sort()).toEqual(['r-app', 'r-m1', 'r-m2', 'r-m3']);

    const nestedSpec = {
      ...flatSpec,
      nodes: flatSpec.nodes.map(n => (n.id.startsWith('m') ? { ...n, kind: 'service' } : n)),
    };
    const compound = compoundOverviewGraph(buildOverviewGraph(nestedSpec, { structuralGroups: true }));
    expect(compound.edges).toHaveLength(1);
    expect(compound.edges[0].source_visual_id).toBe('compound:app-a');
    expect(compound.edges[0].target_visual_id).toBe('infra');
    expect(compound.edges[0].members.map(m => m.relationship.id).sort()).toEqual(['r-app', 'r-m1', 'r-m2', 'r-m3']);
  });
  it('keeps distinct infrastructure instances, kinds, and opposite directions as separate projected edges', () => {
    const spec = {
      groups: [{ id: 'app-x', label: 'Worker App', container: { id: 'e-x' } }],
      nodes: [
        { id: 'nx', name: 'Worker App', kind: 'application', group_id: 'app-x', entity: { id: 'e-x' } },
        { id: 'db1', name: 'LedgerDB', kind: 'database', entity: { id: 'e-db1' } },
        { id: 'db2', name: 'AuditDB', kind: 'database', entity: { id: 'e-db2' } },
        { id: 'q1', name: 'EventBus', kind: 'queue', entity: { id: 'e-q1' } },
      ],
      edges: [
        { source_visual_id: 'nx', target_visual_id: 'db1', members: [{ relationship: { id: 'r1' }, kind: 'depends_on' }] },
        { source_visual_id: 'nx', target_visual_id: 'db2', members: [{ relationship: { id: 'r2' }, kind: 'depends_on' }] },
        { source_visual_id: 'nx', target_visual_id: 'q1', members: [{ relationship: { id: 'r3' }, kind: 'produces' }] },
        { source_visual_id: 'q1', target_visual_id: 'nx', members: [{ relationship: { id: 'r4' }, kind: 'consumes' }] },
      ],
    };
    const overview = buildOverviewGraph(spec);
    expect(overview.edges).toHaveLength(4);
    expect(overview.edges.map(e => `${e.source_visual_id}->${e.target_visual_id}:${e.members[0].kind}`).sort()).toEqual([
      'app-x->db1:depends_on',
      'app-x->db2:depends_on',
      'app-x->q1:produces',
      'q1->app-x:consumes',
    ]);
  });
  it('aggregates compatible mixed evidence statuses into one visual edge with status breakdown', () => {
    const spec = {
      groups: [{ id: 'app-m', label: 'Billing App', container: { id: 'e-m' } }],
      nodes: [
        { id: 'nm', name: 'Billing App', kind: 'application', group_id: 'app-m', entity: { id: 'e-m' } },
        { id: 's1', name: 'Ledger', kind: 'module', group_id: 'app-m', entity: { id: 'e-s1' } },
        { id: 's2', name: 'Invoicer', kind: 'module', group_id: 'app-m', entity: { id: 'e-s2' } },
        { id: 'db', name: 'VaultStore', kind: 'database', entity: { id: 'e-db' } },
      ],
      edges: [
        { source_visual_id: 'nm', target_visual_id: 'db', label: 'database access', members: [{ relationship: { id: 'r-inf' }, kind: 'depends_on', status: 'inferred' }] },
        { source_visual_id: 's1', target_visual_id: 'db', label: 'database access', members: [{ relationship: { id: 'r-sup' }, kind: 'depends_on', status: 'supported' }] },
        { source_visual_id: 's2', target_visual_id: 'db', label: 'database access', members: [{ relationship: { id: 'r-cnf' }, kind: 'depends_on', status: 'confirmed' }] },
        { source_visual_id: 's2', target_visual_id: 'db', label: 'database access', members: [{ relationship: { id: 'r-sup' }, kind: 'depends_on', status: 'supported' }] },
      ],
    };
    const overview = buildOverviewGraph(spec);
    expect(overview.edges).toHaveLength(1);
    expect(overview.edges[0].mixedSupport).toBe(true);
    expect(overview.edges[0].countsByStatus).toEqual({ inferred: 1, supported: 1, confirmed: 1 });
    expect(overview.edges[0].members.map(m => m.relationship.id).sort()).toEqual(['r-cnf', 'r-inf', 'r-sup']);
    expect(overview.edges[0].label).toBe('database access (3)');
  });
  it('flips canonical consumes direction to queue-to-consumer in data_flow without mutating member records', () => {
    const spec = {
      template: 'data_flow',
      groups: [],
      nodes: [
        { id: 'prod', name: 'Ingestor', kind: 'service', entity: { id: 'e-prod' } },
        { id: 'q', name: 'JobQueue', kind: 'queue', entity: { id: 'e-q' } },
        { id: 'cons', name: 'Runner', kind: 'worker', entity: { id: 'e-cons' } },
      ],
      edges: [
        { source_visual_id: 'prod', target_visual_id: 'q', label: 'enqueues task', members: [{ relationship: { id: 'r-p' }, kind: 'produces', status: 'inferred', source: { id: 'e-prod' }, target: { id: 'e-q' } }] },
        { source_visual_id: 'cons', target_visual_id: 'q', label: 'consumes from queue', members: [{ relationship: { id: 'r-c' }, kind: 'consumes', status: 'inferred', source: { id: 'e-cons' }, target: { id: 'e-q' } }] },
      ],
    };
    const graph = buildOverviewGraph(spec);
    expect(graph.edges).toHaveLength(2);
    const consumeEdge = graph.edges.find(e => e.members[0].kind === 'consumes');
    expect(consumeEdge.source_visual_id).toBe('q');
    expect(consumeEdge.target_visual_id).toBe('cons');
    expect(consumeEdge.label).toBe('delivers to consumer');
    expect(consumeEdge.members[0].source.id).toBe('e-cons');
    expect(consumeEdge.members[0].target.id).toBe('e-q');
  });
  it('suppresses redundant app-to-broker edge in system_overview when queue already connects to broker', () => {
    const spec = {
      template: 'system_overview',
      groups: [{ id: 'app', label: 'DispatchApp', container: { id: 'e-app' } }],
      nodes: [
        { id: 'n-app', name: 'DispatchApp', kind: 'application', group_id: 'app', entity: { id: 'e-app' } },
        { id: 'q', name: 'WorkQueue', kind: 'queue', entity: { id: 'e-q' } },
        { id: 'brk', name: 'BusBroker', kind: 'message_broker', entity: { id: 'e-brk' } },
      ],
      edges: [
        { source_visual_id: 'n-app', target_visual_id: 'q', members: [{ relationship: { id: 'r1' }, kind: 'produces' }] },
        { source_visual_id: 'q', target_visual_id: 'brk', members: [{ relationship: { id: 'r2' }, kind: 'depends_on' }] },
        { source_visual_id: 'n-app', target_visual_id: 'brk', members: [{ relationship: { id: 'r3' }, kind: 'depends_on' }] },
      ],
    };
    const graph = buildOverviewGraph(spec);
    expect(graph.edges).toHaveLength(2);
    expect(graph.edges.some(e => e.source_visual_id === 'app' && e.target_visual_id === 'brk')).toBe(false);
  });
});
