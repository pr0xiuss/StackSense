import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { diagramFixture } from '../diagramFixtures.js';
import { DiagramGroup, DiagramNode } from '../../src/components/diagrams/DiagramCanvas.jsx';
import { DiagramInspector } from '../../src/components/diagrams/DiagramInspector.jsx';
import { DiagramView } from '../../src/components/diagrams/DiagramView.jsx';
import { architectureService } from '../../src/services/architectureService.js';
import { redactSafeMetadata } from '../../src/components/diagrams/inspectorUtils.js';

vi.mock('@xyflow/react', () => ({
  ReactFlowProvider: ({ children }) => children,
  ReactFlow: ({ onInit }) => {
    React.useEffect(() => {
      onInit?.();
    }, [onInit]);
    return <div data-testid="rf-mock" />;
  },
  Controls: () => null,
  Handle: () => null,
  Position: { Top: 'top', Bottom: 'bottom' },
  useReactFlow: () => ({ fitView: vi.fn(), setCenter: vi.fn() }),
}));

const VERSION_ID = '00000000-0000-0000-0000-000000000005';
const PROJECT_ID = '00000000-0000-0000-0000-000000000001';

describe('Universal Architecture Diagram Inspector', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('supports clicking application boundaries, summary groups, leaf nodes, and keyboard activation without bubbling', () => {
    const onSelectGroup = vi.fn();
    const onSelect = vi.fn();
    const appGroup = {
      id: 'dg:app',
      kind: 'canonical_container',
      rule: 'canonical_contains_v1',
      label: 'express application',
      membership_count: 10,
    };
    const endpointsGroup = {
      id: 'dg:endpoints',
      kind: 'presentation_layer',
      rule: 'presentation_role_owner_v1',
      label: 'Endpoints · 2',
      parent_group_id: 'dg:app',
      membership_count: 2,
    };
    const leafNode = {
      id: 'dn:pg',
      name: 'PostgreSQL',
      kind: 'database',
      status: 'supported',
      category: 'persistence',
      entity: { id: 'ent-pg', logical_id: 'architecture://.../pg', record_type: 'entity' },
    };

    const { rerender } = render(
      <DiagramGroup
        data={{
          item: appGroup,
          box: { width: 400000, height: 300000 },
          labels: [],
          glyphs: new Map(),
          collapsed: false,
          onSelectGroup,
        }}
      />
    );
    const appBtn = screen.getByRole('button', { name: 'Inspect express application' });
    fireEvent.click(appBtn);
    expect(onSelectGroup).toHaveBeenCalledWith(appGroup);
    fireEvent.keyDown(appBtn, { key: 'Enter' });
    expect(onSelectGroup).toHaveBeenCalledTimes(2);

    rerender(
      <DiagramGroup
        data={{
          item: endpointsGroup,
          box: { width: 200000, height: 80000 },
          labels: [],
          glyphs: new Map(),
          collapsed: false,
          onSelectGroup,
        }}
      />
    );
    const epBtn = screen.getByRole('button', { name: 'Inspect Endpoints · 2' });
    fireEvent.click(epBtn);
    expect(onSelectGroup).toHaveBeenCalledWith(endpointsGroup);

    rerender(
      <DiagramNode
        data={{
          item: leafNode,
          box: { width: 180000, height: 70000 },
          labels: [],
          glyphs: new Map(),
          onSelect,
        }}
      />
    );
    const nodeBtn = screen.getByRole('button', { name: 'database: PostgreSQL; supported' });
    fireEvent.click(nodeBtn);
    expect(onSelect).toHaveBeenCalledWith(leafNode.entity);
    fireEvent.keyDown(nodeBtn, { key: ' ' });
    expect(onSelect).toHaveBeenCalledTimes(2);
    fireEvent.keyDown(nodeBtn, { key: 'Escape' });
    expect(onSelect).toHaveBeenCalledWith(null);
  });

  it('inspects application boundary hierarchy, navigates into child Endpoints group, lists real endpoints, and drills into member details', async () => {
    const base = diagramFixture('component_architecture');
    const appGroup = {
      id: `dg:${'a'.repeat(64)}`,
      kind: 'canonical_container',
      rule: 'canonical_contains_v1',
      label: 'django application',
      parent_group_id: null,
      container: { id: 'app-django', logical_id: 'architecture://.../django~application', record_type: 'entity' },
      membership_count: 11,
      collapsed_default: false,
      visible_member_ids: [],
    };
    const endpointsGroup = {
      id: `dg:${'b'.repeat(64)}`,
      kind: 'presentation_layer',
      rule: 'presentation_role_owner_v1',
      label: 'Endpoints · 2',
      parent_group_id: appGroup.id,
      container: null,
      membership_count: 2,
      collapsed_default: false,
      visible_member_ids: [],
    };
    const spec = { ...base.spec, groups: [appGroup, endpointsGroup] };

    const ep1 = 'ep-11111111-1111-1111-1111-111111111111';
    const ep2 = 'ep-22222222-2222-2222-2222-222222222222';

    vi.spyOn(architectureService, 'getEntity').mockImplementation(async (_v, eid) => {
      if (eid === 'app-django') {
        return {
          id: 'app-django',
          name: 'django application',
          kind: 'application',
          status: 'confirmed',
          logical_id: 'architecture://.../django~application',
          metadata: { framework: 'Django', source_path: 'backend_django' },
          evidence_ids: ['ev-app'],
        };
      }
      return {
        id: eid,
        name: eid === ep1 ? 'GET /api/health' : 'POST /api/auth/login',
        kind: 'endpoint',
        status: eid === ep1 ? 'supported' : 'confirmed',
        logical_id: `architecture://.../${eid}`,
        metadata: { source_path: eid === ep1 ? 'backend/api/health.py' : 'backend/api/auth.py' },
        evidence_ids: ['ev-1'],
      };
    });
    vi.spyOn(architectureService, 'listEvidence').mockResolvedValue({
      items: [
        {
          id: 'ev-1',
          source_record_type: 'endpoint_route',
          strength: 'framework_structural',
          polarity: 'supporting',
          source_range: { path: 'backend/api/health.py', start_line: 14 },
        },
      ],
      total: 1,
    });
    vi.spyOn(architectureService, 'listRelationships').mockResolvedValue({
      items: [
        {
          id: 'rel-1',
          kind: 'routes_to',
          status: 'supported',
          source_entity_id: ep1,
          target_entity_id: 'ctrl-1',
          source_logical_id: 'architecture://.../GET~health',
          target_logical_id: 'architecture://.../HealthController',
        },
      ],
      total: 1,
    });

    const onSelectGroup = vi.fn();
    const onClose = vi.fn();

    const { rerender } = render(
      <DiagramInspector
        selectedGroup={appGroup}
        spec={spec}
        members={{ items: [], total: 11, next_cursor: null }}
        membersBusy={false}
        versionId={VERSION_ID}
        projectId={PROJECT_ID}
        onSelectGroup={onSelectGroup}
        onClose={onClose}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Django')).toBeInTheDocument();
    });
    expect(screen.getByText('Application boundary')).toBeInTheDocument();
    expect(screen.getByText('Internal structure (1 groups)')).toBeInTheDocument();
    expect(screen.getByText('Endpoints · 2')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Inspect group' }));
    expect(onSelectGroup).toHaveBeenCalledWith(endpointsGroup);

    // Transition to child Endpoints · 2 group with real endpoint members
    rerender(
      <DiagramInspector
        selectedGroup={endpointsGroup}
        spec={spec}
        members={{
          items: [
            { record: { id: ep1, logical_id: 'architecture://.../GET~health', record_type: 'endpoint' }, reason: null },
            { record: { id: ep2, logical_id: 'architecture://.../POST~login', record_type: 'endpoint' }, reason: null },
          ],
          total: 2,
          next_cursor: null,
        }}
        membersBusy={false}
        versionId={VERSION_ID}
        projectId={PROJECT_ID}
        onSelectGroup={onSelectGroup}
        onClose={onClose}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('GET /api/health')).toBeInTheDocument();
      expect(screen.getByText('POST /api/auth/login')).toBeInTheDocument();
    });
    expect(screen.getByText('backend/api/health.py')).toBeInTheDocument();
    expect(screen.getByText('backend/api/auth.py')).toBeInTheDocument();

    // Parent breadcrumb back button
    fireEvent.click(screen.getByRole('button', { name: 'Back to django application' }));
    expect(onSelectGroup).toHaveBeenCalledWith(appGroup);

    // Drill into GET /api/health
    fireEvent.click(screen.getAllByRole('button', { name: 'Inspect member' })[0]);
    await waitFor(() => {
      expect(screen.getByText('Relationships (1)')).toBeInTheDocument();
      expect(screen.getByText('Outgoing (1)')).toBeInTheDocument();
      expect(screen.getByText('backend/api/health.py:14')).toBeInTheDocument();
    });

    // Return to Endpoints · 2 group
    fireEvent.click(screen.getByRole('button', { name: 'Endpoints · 2' }));
    await waitFor(() => {
      expect(screen.getByText('POST /api/auth/login')).toBeInTheDocument();
    });

    // Close inspector
    fireEvent.click(screen.getByRole('button', { name: 'Close inspector' }));
    expect(onClose).toHaveBeenCalled();
  });

  it('handles empty presentation-only containers without inventing a canonical UUID', () => {
    const base = diagramFixture('system_overview');
    const emptyGroup = {
      id: `dg:${'c'.repeat(64)}`,
      kind: 'presentation_layer',
      rule: 'presentation_role_owner_v1',
      label: 'Auxiliary group',
      parent_group_id: null,
      container: null,
      membership_count: 0,
      collapsed_default: false,
      visible_member_ids: [],
    };
    render(
      <DiagramInspector
        selectedGroup={emptyGroup}
        spec={{ ...base.spec, groups: [emptyGroup] }}
        versionId={VERSION_ID}
        projectId={PROJECT_ID}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByText('Presentation container')).toBeInTheDocument();
    expect(screen.getByText(/presentation-only container with no canonical entity identity/i)).toBeInTheDocument();
  });

  it('supports search, kind filtering, and pagination for large summary groups', async () => {
    const base = diagramFixture('component_architecture');
    const largeGroup = {
      id: `dg:${'d'.repeat(64)}`,
      kind: 'presentation_layer',
      rule: 'presentation_role_owner_v1',
      label: 'Services · 25',
      parent_group_id: null,
      container: null,
      membership_count: 25,
      collapsed_default: false,
      visible_member_ids: [],
    };
    const items = Array.from({ length: 6 }, (_, idx) => ({
      record: {
        id: `svc-${idx}`,
        logical_id: `architecture://.../service~${idx}`,
        record_type: 'entity',
      },
      reason: null,
    }));

    vi.spyOn(architectureService, 'getEntity').mockImplementation(async (_v, eid) => ({
      id: eid,
      name: eid === 'svc-0' ? 'AuthService' : `WorkerTask-${eid}`,
      kind: eid === 'svc-0' ? 'service' : 'worker',
      status: 'supported',
      metadata: { source_path: `src/${eid}.py` },
      evidence_ids: [],
    }));
    vi.spyOn(architectureService, 'listEvidence').mockResolvedValue({ items: [], total: 0 });
    const onLoadMore = vi.fn();

    render(
      <DiagramInspector
        selectedGroup={largeGroup}
        spec={{ ...base.spec, groups: [largeGroup] }}
        members={{ items, total: 25, next_cursor: 'cursor-page-2' }}
        membersBusy={false}
        versionId={VERSION_ID}
        projectId={PROJECT_ID}
        onRequestMembers={onLoadMore}
        onClose={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('AuthService')).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText('Filter members'), { target: { value: 'AuthService' } });
    expect(screen.getByText('AuthService')).toBeInTheDocument();
    expect(screen.queryByText('WorkerTask-svc-1')).toBeNull();

    fireEvent.change(screen.getByLabelText('Filter members'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Filter by entity kind'), { target: { value: 'worker' } });
    expect(screen.queryByText('AuthService')).toBeNull();
    expect(screen.getByText('WorkerTask-svc-1')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Load more members' }));
    expect(onLoadMore).toHaveBeenCalledWith('cursor-page-2');
  });

  it('inspects aggregated relationship edges with mixed statuses and member evidence', () => {
    const base = diagramFixture('data_flow');
    const edge = {
      ...base.spec.edges[0],
      kind: 'persists_to',
      label: 'writes data (2)',
      mixed_status: true,
      statuses: [
        { status: 'confirmed', count: 1 },
        { status: 'inferred', count: 1 },
      ],
      members: [
        {
          relationship: { id: 'rel-1', logical_id: 'architecture://.../rel1', record_type: 'relationship' },
          source: { id: 'src-1', logical_id: 'architecture://.../AnalysisRepository', record_type: 'entity' },
          target: { id: 'tgt-1', logical_id: 'architecture://.../PostgreSQL', record_type: 'entity' },
          kind: 'persists_to',
          status: 'confirmed',
          evidence: [{ id: 'ev-1', logical_id: 'evidence://.../ev1', record_type: 'evidence' }],
        },
        {
          relationship: { id: 'rel-2', logical_id: 'architecture://.../rel2', record_type: 'relationship' },
          source: { id: 'src-2', logical_id: 'architecture://.../DeliveryRepository', record_type: 'entity' },
          target: { id: 'tgt-1', logical_id: 'architecture://.../PostgreSQL', record_type: 'entity' },
          kind: 'persists_to',
          status: 'inferred',
          evidence: [],
        },
      ],
    };

    render(
      <DiagramInspector
        selectedRelationship={edge}
        spec={base.spec}
        versionId={VERSION_ID}
        projectId={PROJECT_ID}
        onClose={vi.fn()}
      />
    );

    expect(screen.getByText('writes data (2)')).toBeInTheDocument();
    expect(screen.getByText('Mixed statuses')).toBeInTheDocument();
    expect(screen.getByText('confirmed: 1 · inferred: 1')).toBeInTheDocument();
    expect(screen.getByText('Member relationships (2)')).toBeInTheDocument();
    expect(screen.getByText('AnalysisRepository → PostgreSQL')).toBeInTheDocument();
    expect(screen.getByText('DeliveryRepository → PostgreSQL')).toBeInTheDocument();
    expect(screen.getByText(/Data Flow preserves canonical relationship direction/i)).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: 'Details' })[0]);
    expect(screen.getByText('architecture://.../rel1')).toBeInTheDocument();
    expect(screen.getByText('evidence://.../ev1')).toBeInTheDocument();
  });

  it('redacts sensitive credential and connection-string metadata keys', () => {
    const cleaned = redactSafeMetadata({
      source_path: 'backend/config.py',
      framework: 'FastAPI',
      database_password: 'secret',
      dsn: 'postgresql://user:pass@localhost/db',
      api_token: 'tok_123',
      url: 'postgresql://admin:pw@db:5432/app',
    });
    expect(cleaned).toEqual({ source_path: 'backend/config.py', framework: 'FastAPI' });
  });

  it.each(['system_overview', 'component_architecture', 'dependency_map', 'data_flow'])(
    'renders unified inspector consistently for %s template',
    async (template) => {
      const prepared = diagramFixture(template);
      const requestView = vi.fn();
      const requestMembers = vi.fn().mockResolvedValue({
        diagram_id: prepared.spec.diagram_id,
        base_generation_id: prepared.base_generation_id,
        base_digest: prepared.spec.semantic_digest,
        group_id: null,
        items: [],
        total: 0,
        limit: 20,
        next_cursor: null,
      });

      render(
        <DiagramView
          prepared={prepared}
          requestView={requestView}
          requestMembers={requestMembers}
          versionId={null}
          projectId={null}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Architecture details')).toBeInTheDocument();
      });
      expect(screen.getByText('Select an element to inspect its canonical status and evidence.')).toBeInTheDocument();
    }
  );
});
