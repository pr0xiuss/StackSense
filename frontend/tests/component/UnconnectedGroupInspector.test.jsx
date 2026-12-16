import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { diagramFixture } from '../diagramFixtures.js';
import { DiagramGroup } from '../../src/components/diagrams/DiagramCanvas.jsx';
import { DiagramView } from '../../src/components/diagrams/DiagramView.jsx';
import { architectureService } from '../../src/services/architectureService.js';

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

describe('System Overview Unconnected declarations inspector', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('makes presentation_unconnected_v1 clickable and keyboard-activatable without affecting other groups', () => {
    const onSelectGroup = vi.fn();
    const unconnected = {
      id: 'dg:unconn',
      kind: 'presentation_layer',
      rule: 'presentation_unconnected_v1',
      label: 'Unconnected declarations · 2',
      membership_count: 2,
    };
    const normalGroup = {
      id: 'dg:normal',
      kind: 'canonical_container',
      rule: 'application_boundary_v1',
      label: 'FastAPI application',
      membership_count: 5,
    };

    const { rerender } = render(
      <DiagramGroup
        data={{
          item: unconnected,
          box: { width: 240000, height: 80000 },
          labels: [],
          glyphs: new Map(),
          collapsed: false,
          onSelectGroup,
        }}
      />
    );
    const btn = screen.getByRole('button', { name: 'Inspect Unconnected declarations · 2' });
    fireEvent.click(btn);
    expect(onSelectGroup).toHaveBeenCalledWith(unconnected);
    fireEvent.keyDown(btn, { key: 'Enter' });
    expect(onSelectGroup).toHaveBeenCalledTimes(2);

    rerender(
      <DiagramGroup
        data={{
          item: normalGroup,
          box: { width: 240000, height: 80000 },
          labels: [],
          glyphs: new Map(),
          collapsed: false,
          onSelectGroup,
        }}
      />
    );
    const appBtn = screen.getByRole('button', { name: 'Inspect FastAPI application' });
    fireEvent.click(appBtn);
    expect(onSelectGroup).toHaveBeenCalledWith(normalGroup);
  });

  it('resolves canonical members, evidence, and member detail view for exact version', async () => {
    const base = diagramFixture('system_overview');
    const unconnGroup = {
      id: `dg:${'9'.repeat(64)}`,
      kind: 'presentation_layer',
      rule: 'presentation_unconnected_v1',
      label: 'Unconnected declarations · 2',
      membership_count: 2,
      parent_group_id: null,
      container: null,
      collapsed_default: false,
      visible_member_ids: [],
    };
    const spec = { ...base.spec, groups: [...base.spec.groups, unconnGroup] };
    const layout = {
      ...base.layout,
      groups: [
        ...base.layout.groups,
        { id: unconnGroup.id, box: { x: 0, y: 0, width: 240000, height: 80000 } },
      ],
    };
    const prepared = { ...base, spec, layout };

    const m1 = '11111111-1111-1111-1111-111111111111';
    const m2 = '22222222-2222-2222-2222-222222222222';
    const requestMembers = vi.fn().mockResolvedValue({
      generation_id: base.descriptor.reference.generation_id,
      semantic_digest: spec.semantic_digest,
      group_id: unconnGroup.id,
      items: [
        {
          record: {
            id: m1,
            logical_id: `architecture://project/${base.spec.scope.project_id}/repository/${base.spec.scope.repository_id}/database/deployment/infra%2Fdocker%2Fcompose.yml~postgres`,
            record_type: 'entity',
          },
          reason: 'unconnected_declaration',
        },
        {
          record: {
            id: m2,
            logical_id: `architecture://project/${base.spec.scope.project_id}/repository/${base.spec.scope.repository_id}/database/deployment/infra%2Fdocker%2Fsearch.compose.yml~elasticsearch`,
            record_type: 'entity',
          },
          reason: 'unconnected_declaration',
        },
      ],
      total: 2,
      next_cursor: null,
    });

    vi.spyOn(architectureService, 'getEntity').mockImplementation(async (_v, eid) => ({
      id: eid,
      display_name: eid === m1 ? 'PostgreSQL (postgres, declared)' : 'Elasticsearch (elasticsearch, declared)',
      kind: 'database',
      status: 'supported',
      logical_id: `architecture://.../${eid}`,
      metadata: {
        source_path: eid === m1 ? 'infra/docker/compose.yml' : 'infra/docker/search.compose.yml',
      },
    }));
    vi.spyOn(architectureService, 'listEvidence').mockResolvedValue({
      items: [
        {
          id: 'ev-1',
          source_record_type: 'compose_service',
          strength: 'configuration',
          polarity: 'supporting',
          source_range: { path: 'infra/docker/compose.yml', start_line: 12 },
        },
      ],
      total: 1,
    });
    vi.spyOn(architectureService, 'listRelationships').mockResolvedValue({ items: [], total: 0 });

    // Render UnconnectedGroupInspector directly via DiagramView by triggering DiagramGroup click?
    // Since ReactFlow is mocked, render DiagramGroup with onSelectGroup or test UnconnectedGroupInspector directly:
    const { UnconnectedGroupInspector } = await import('../../src/components/diagrams/UnconnectedGroupInspector.jsx');
    const membersPage = await requestMembers();
    const onClose = vi.fn();

    render(
      <UnconnectedGroupInspector
        group={unconnGroup}
        spec={spec}
        members={membersPage}
        membersBusy={false}
        versionId={spec.scope.architecture_version_id}
        projectId={spec.scope.project_id}
        onClose={onClose}
      />
    );

    expect(screen.getByText('Unconnected declarations')).toBeInTheDocument();
    expect(screen.getByText('2 members')).toBeInTheDocument();
    expect(screen.getByText('Presentation group')).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText('PostgreSQL (postgres, declared)')).toBeInTheDocument();
      expect(screen.getByText('Elasticsearch (elasticsearch, declared)')).toBeInTheDocument();
    });
    expect(screen.getByText('infra/docker/compose.yml')).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: 'Inspect member' })[0]);
    await waitFor(() => {
      expect(
        screen.getByText(
          'No architectural relationships are recorded for this entity in the selected Architecture Version.'
        )
      ).toBeInTheDocument();
    });
    expect(screen.getByText('infra/docker/compose.yml:12')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Back to group overview' }));
    expect(screen.getByText('2 members')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Close inspector' }));
    expect(onClose).toHaveBeenCalled();
  });
});
