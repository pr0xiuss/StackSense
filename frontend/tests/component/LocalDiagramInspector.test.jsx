import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { LocalDiagramInspector } from '../../src/components/intelligence/LocalDiagramInspector.jsx';
import { diagramFixture } from '../diagramFixtures.js';

describe('local diagram inspector', () => {
  it('shows real canonical entity details and forwards actions', () => {
    const { spec } = diagramFixture();
    const node = spec.nodes[0];
    const onFocus = vi.fn(), onEvidence = vi.fn();
    render(<LocalDiagramInspector spec={spec} selection={node.entity} onClose={vi.fn()} onFocus={onFocus} onEvidence={onEvidence} />);
    expect(screen.getByRole('heading', { name: node.name })).toBeInTheDocument();
    expect(screen.getByText(node.entity.logical_id)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Focus on map' }));
    fireEvent.click(screen.getByRole('button', { name: 'View evidence' }));
    expect(onFocus).toHaveBeenCalledWith(node.id);
    expect(onEvidence).toHaveBeenCalledWith({ ...node.entity, name: node.name });
  });

  it('shows relationship direction, type and canonical records', () => {
    const { spec } = diagramFixture();
    const relationship = spec.edges[0];
    render(<LocalDiagramInspector spec={spec} relationship={relationship} onClose={vi.fn()} />);
    expect(screen.getByLabelText('Selected relationship')).toBeInTheDocument();
    expect(screen.getByText('Source → destination')).toBeInTheDocument();
    expect(screen.getByText(relationship.members[0].relationship.logical_id)).toBeInTheDocument();
    expect(screen.getByText(relationship.members[0].source.logical_id)).toBeInTheDocument();
    expect(screen.getByText(relationship.members[0].target.logical_id)).toBeInTheDocument();
  });

  it('shows presentation group members and opens the selected original entity', () => {
    const { spec } = diagramFixture();
    const member = spec.nodes[0];
    const onSelectMember = vi.fn();
    render(<LocalDiagramInspector spec={spec} groupSelection={{ label: 'Analysis services', boundary: 'FastAPI', members: [member] }} onClose={vi.fn()} onSelectMember={onSelectMember} />);
    expect(screen.getByLabelText('Selected group')).toBeInTheDocument();
    expect(screen.getByText(member.name)).toBeInTheDocument();
    expect(screen.getByText(/presentation aid, not a canonical architecture entity/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View details' }));
    expect(onSelectMember).toHaveBeenCalledWith(member);
  });
});
