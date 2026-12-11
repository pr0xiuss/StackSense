import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ArchitectureEntityBrowser } from '../../src/components/intelligence/ArchitectureEntityBrowser.jsx';
import {
  buildProgressiveArchitectureView,
  classifyArchitectureEntities,
  filterClassifiedEntities,
} from '../../src/services/architectureBrowser.js';
import { buildOverviewGraph } from '../../src/services/overviewGraph.js';
import { architectureService } from '../../src/services/architectureService.js';

vi.mock('../../src/services/architectureService.js', () => ({
  architectureService: {
    listEntities: vi.fn(),
    listRelationships: vi.fn(),
  },
}));

const sampleEntities = [
  { id: 'e-app', logical_id: 'app://gateway', name: 'Gateway App', kind: 'application', status: 'confirmed', metadata: { application_namespace: 'root:gateway' } },
  { id: 'e-ctrl', logical_id: 'ctrl://orders', name: 'Orders Controller', kind: 'controller', status: 'confirmed', metadata: { application_namespace: 'root:gateway' } },
  { id: 'e-svc', logical_id: 'svc://billing', name: 'Billing Service', kind: 'service', status: 'confirmed', metadata: { application_namespace: 'root:gateway' } },
  { id: 'e-wrk', logical_id: 'wrk://invoice', name: 'Invoice Worker', kind: 'worker', status: 'inferred', metadata: { application_namespace: 'root:gateway' } },
  { id: 'e-db', logical_id: 'db://ledger', name: 'LedgerDB', kind: 'database', status: 'confirmed', metadata: {} },
  { id: 'e-hub', logical_id: 'comp://pipeline', name: 'EventPipeline', kind: 'component', status: 'confirmed', metadata: { application_namespace: 'root:gateway' } },
  { id: 'e-ui1', logical_id: 'comp://layout', name: 'ShellLayout', kind: 'component', status: 'confirmed', metadata: { application_namespace: 'root:client' } },
  { id: 'e-ui2', logical_id: 'comp://sidebar', name: 'NavSidebar', kind: 'component', status: 'confirmed', metadata: { application_namespace: 'root:client' } },
  { id: 'e-unk', logical_id: 'mod://orphan', name: 'MysteryHelper', kind: 'module', status: 'unresolved', metadata: {} },
];

const sampleRelationships = [
  { logical_id: 'r1', kind: 'calls', source_logical_id: 'ctrl://orders', target_logical_id: 'svc://billing' },
  { logical_id: 'r2', kind: 'depends_on', source_logical_id: 'svc://billing', target_logical_id: 'db://ledger' },
  { logical_id: 'r3', kind: 'depends_on', source_logical_id: 'comp://pipeline', target_logical_id: 'db://ledger' },
  { logical_id: 'r4', kind: 'calls', source_logical_id: 'comp://pipeline', target_logical_id: 'svc://billing' },
  { logical_id: 'r5', kind: 'calls', source_logical_id: 'comp://pipeline', target_logical_id: 'ctrl://orders' },
];

describe('architectureBrowser classification and UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('ranks application boundaries, controllers/services, hubs, and separates isolated UI leaves and unclassified items', () => {
    const classified = classifyArchitectureEntities(sampleEntities, sampleRelationships);
    const byId = Object.fromEntries(classified.map(i => [i.id, i]));
    expect(byId['e-app'].categoryId).toBe('applications');
    expect(byId['e-ctrl'].categoryId).toBe('controllers_services');
    expect(byId['e-svc'].categoryId).toBe('controllers_services');
    expect(byId['e-wrk'].categoryId).toBe('workers');
    expect(byId['e-db'].categoryId).toBe('data_infra');
    expect(byId['e-hub'].categoryId).toBe('subsystems');
    expect(byId['e-ui1'].categoryId).toBe('implementation_details');
    expect(byId['e-ui2'].categoryId).toBe('implementation_details');
    expect(byId['e-unk'].categoryId).toBe('unclassified');
    expect(byId['e-app'].relevanceScore).toBeGreaterThan(byId['e-ui2'].relevanceScore);
  });

  it('filters by search, category, application, and kind', () => {
    const classified = classifyArchitectureEntities(sampleEntities, sampleRelationships);
    expect(filterClassifiedEntities(classified, { application: 'root:client' }).map(i => i.id).sort()).toEqual(['e-ui1', 'e-ui2']);
    expect(filterClassifiedEntities(classified, { kind: 'worker' }).map(i => i.id)).toEqual(['e-wrk']);
    expect(filterClassifiedEntities(classified, { search: 'Pipeline' }).map(i => i.id)).toEqual(['e-hub']);
  });

  it('builds a progressive architecture view with application trees, infrastructure, high-impact services/workers, and unclassified items', () => {
    const classified = classifyArchitectureEntities(sampleEntities, sampleRelationships);
    const view = buildProgressiveArchitectureView(classified);

    expect(view.appTrees).toHaveLength(1);
    expect(view.appTrees[0].app.id).toBe('e-app');
    expect(view.appTrees[0].ownedCount).toBe(4);
    expect(view.appTrees[0].groups.map(g => g.id)).toEqual(['services', 'controllers', 'workers', 'subsystems']);
    expect(view.infraAndExternal.map(i => i.id)).toEqual(['e-db']);
    expect(view.highImpactWorkersAndServices.map(i => i.id)).toEqual(['e-svc']);
    expect(view.orphanedOrShared.map(i => i.id).sort()).toEqual(['e-ui1', 'e-ui2']);
    expect(view.unclassified.map(i => i.id)).toEqual(['e-unk']);
  });

  it('supports Architecture Browser progressive app expansion and All Canonical Entities server-side search/pagination', async () => {
    architectureService.listEntities.mockImplementation(async (_v, opts) => {
      if (opts.search === 'NavSidebar') {
        return { items: [sampleEntities[7]], total: 1, limit: 30, offset: 0 };
      }
      if (opts.limit === 30) {
        return { items: sampleEntities, total: 120, limit: opts.limit, offset: opts.offset };
      }
      return { items: sampleEntities, total: sampleEntities.length, limit: opts.limit, offset: opts.offset };
    });
    architectureService.listRelationships.mockResolvedValue({ items: sampleRelationships, total: sampleRelationships.length });

    const onExplore = vi.fn();
    render(<ArchitectureEntityBrowser versionId="ver-1" projectId="proj-1" onExplore={onExplore} />);
    fireEvent.click(screen.getByText('Explore architecture & canonical entities'));

    expect(await screen.findByText('Gateway App')).toBeInTheDocument();
    expect(screen.getByText('LedgerDB')).toBeInTheDocument();
    // Controllers, subsystems, and isolated UI leaves are hidden at top level until inspected
    expect(screen.queryByText('Orders Controller')).not.toBeInTheDocument();
    expect(screen.queryByText('NavSidebar')).not.toBeInTheDocument();

    // Expanding Gateway App reveals its owned architectural groups and components
    fireEvent.click(screen.getByRole('button', { name: /Inspect components \(4\)/i }));
    expect(await screen.findByText('Orders Controller')).toBeInTheDocument();
    expect(screen.getByText('EventPipeline')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: 'All Canonical Entities' }));
    expect(await screen.findByText(/1–9 of 120/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Search entities'), { target: { value: 'NavSidebar' } });
    await waitFor(() => {
      expect(architectureService.listEntities).toHaveBeenCalledWith('ver-1', expect.objectContaining({ projectId: 'proj-1', search: 'NavSidebar', offset: 0 }));
    });
    expect(await screen.findByText(/NavSidebar/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Explore' }));
    expect(onExplore).toHaveBeenCalledWith({ name: 'NavSidebar', entity: { id: 'e-ui2' } });
  });

  it('renders a singleton component in a scoped view as its actual entity node without a one-member group', () => {
    const spec = {
      template: 'component_architecture',
      groups: [],
      nodes: [{ id: 'n-ui', name: 'NavSidebar', kind: 'component', entity: { id: 'e-ui2' } }],
      edges: [],
    };
    const graph = buildOverviewGraph(spec, { includeDetails: true, isScopedView: true });
    expect(graph.nodes).toHaveLength(1);
    expect(graph.nodes[0].label).toBe('NavSidebar');
    expect(graph.nodes[0].isBoundary).toBe(false);
    expect(graph.nodes[0].members).toBeUndefined();
  });

  it('groups passive modules and endpoints in large scoped application views while keeping architectural nodes visible', () => {
    const endpoints = Array.from({ length: 12 }, (_, idx) => ({
      id: `ep-${idx}`, name: `/api/item/${idx}`, kind: 'endpoint', group_id: 'grp-app', entity: { id: `e-ep-${idx}` },
    }));
    const modules = Array.from({ length: 8 }, (_, idx) => ({
      id: `mod-${idx}`, name: `helper_${idx}.py`, kind: 'module', group_id: 'grp-app', entity: { id: `e-mod-${idx}` },
    }));
    const spec = {
      template: 'system_overview',
      groups: [{ id: 'grp-app', label: 'express application', kind: 'canonical_container', container: { id: 'e-app' } }],
      nodes: [
        { id: 'n-app', name: 'express application', kind: 'application', group_id: 'grp-app', entity: { id: 'e-app' } },
        { id: 'n-ctrl', name: 'Orders Controller', kind: 'controller', group_id: 'grp-app', entity: { id: 'e-ctrl' } },
        { id: 'n-db', name: 'PostgreSQL', kind: 'database', entity: { id: 'e-db' } },
        ...endpoints,
        ...modules,
      ],
      edges: [
        { id: 'ed-1', source_visual_id: 'n-ctrl', target_visual_id: 'n-db', label: 'depends_on', members: [{ id: 'r1', kind: 'depends_on' }] },
      ],
    };
    const graph = buildOverviewGraph(spec, { includeDetails: true, isScopedView: true });
    const labels = graph.nodes.map(n => n.label);
    expect(labels).toContain('Orders Controller');
    expect(labels).toContain('PostgreSQL');
    expect(labels).toContain('Endpoints');
    expect(labels).toContain('Modules');
    expect(labels).not.toContain('/api/item/0');
    expect(labels).not.toContain('helper_0.py');
  });
});
