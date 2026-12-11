import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import AnalysisDetailPage from '../../src/pages/AnalysisDetailPage.jsx';

vi.mock('../../src/components/dashboard/DashboardHeader.jsx', () => ({ default: () => null }));
vi.mock('../../src/components/analysis/AnalysisHeader.jsx', () => ({ default: () => null }));
vi.mock('../../src/components/analysis/AnalysisProgress.jsx', () => ({ default: () => null }));
vi.mock('../../src/hooks/useProjectRole.js', () => ({ useProjectRole: () => ({}) }));
vi.mock('../../src/hooks/useAnalysisLiveStatus.js', () => ({
  useAnalysisLiveStatus: () => ({ analysis: { status: 'COMPLETED', completeness: null }, loading: false }),
}));
vi.mock('../../src/services/projectService.js', () => ({ projectService: { getProject: vi.fn().mockResolvedValue(null) } }));
vi.mock('../../src/services/repositoryService.js', () => ({ repositoryService: { getRepository: vi.fn().mockResolvedValue(null) } }));

describe('analysis coverage', () => {
  it('does not report full coverage or zero failures when completeness is unavailable', () => {
    render(<AnalysisDetailPage projectId="project" repositoryId="repository" analysisId="analysis" />);
    expect(screen.getAllByText('Unavailable')).toHaveLength(5);
    expect(screen.queryByText('No (Full Coverage)')).not.toBeInTheDocument();
  });
});
