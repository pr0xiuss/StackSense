/**
 * Diagram Service (Frontend)
 *
 * Interacts with C2 diagram collection, summaries, generations, layout, views, and exports.
 */
import { apiClient } from './apiClient.js';
import { validateDiagramSpec as validateLocalSpec, validateLayoutSpec as validateLocalLayout } from '../contracts/diagramContracts.js';
import {
  validateDiagramCollection,
  validateDiagramSummary,
  validateGenerationPage,
  validateDiagramSpec,
  validateLayoutSpec,
  validateDiagramViewResponse,
  validateMemberPage,
  validatePreparedDiagram,
} from '../contracts/intelligenceContracts.js';

export const diagramService = {
  async getLocalSpec(versionId, template, { projectId, signal, view } = {}) {
    const url = `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/local-spec?project_id=${encodeURIComponent(projectId)}`;
    const data = view
      ? await apiClient.post(url, view, { signal, timeoutMs: 180000 })
      : await apiClient.get(url, { signal, timeoutMs: 180000 });
    if (data?.mode !== 'local_unpublished') throw new Error('Invalid local diagram response.');
    await validateLocalSpec(data.spec);
    if (data.spec.scope.project_id !== projectId || data.spec.scope.architecture_version_id !== versionId || data.spec.template !== template) {
      throw new Error('Local diagram scope mismatch.');
    }
    return data;
  },
  async getLocalPreview(versionId, template, { projectId, signal } = {}) {
    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/local-preview?project_id=${encodeURIComponent(projectId)}`,
      { signal, timeoutMs: 180000 },
    );
    if (data?.mode !== 'local_unpublished' || typeof data.svg_base64 !== 'string' || !/^[A-Za-z0-9+/]*={0,2}$/.test(data.svg_base64)) {
      throw new Error('Invalid local diagram response.');
    }
    await validateLocalSpec(data.spec);
    await validateLocalLayout(data.layout, data.spec);
    if (data.spec.scope.project_id !== projectId || data.spec.scope.architecture_version_id !== versionId || data.spec.template !== template) {
      throw new Error('Local diagram scope mismatch.');
    }
    return data;
  },
  /**
   * Retrieve four-template DiagramCollection.
   */
  async getDiagrams(versionId, { projectId, signal, ...options } = {}) {
    if (!versionId) throw new Error('versionId is required');
    if (!projectId) throw new Error('projectId is required');

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams?project_id=${encodeURIComponent(projectId)}`,
      { signal, ...options }
    );
    return validateDiagramCollection(data);
  },

  /**
   * Retrieve DiagramSummary for a specific template.
   */
  async getDiagramSummary(versionId, template, { projectId, generationId, signal, ...options } = {}) {
    if (!versionId) throw new Error('versionId is required');
    if (!template) throw new Error('template is required');
    if (!projectId) throw new Error('projectId is required');

    const qs = new URLSearchParams({ project_id: projectId });
    if (generationId) qs.set('generation_id', generationId);

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}?${qs.toString()}`,
      { signal, ...options }
    );
    return validateDiagramSummary(data);
  },

  /**
   * Retrieve paginated generation history for a template.
   */
  async getDiagramGenerations(versionId, template, params = {}, { signal, ...options } = {}) {
    if (!versionId) throw new Error('versionId is required');
    if (!template) throw new Error('template is required');
    if (!params.projectId) throw new Error('projectId is required');

    const qs = new URLSearchParams({ project_id: params.projectId });
    if (params.limit) qs.set('limit', String(params.limit));
    if (params.cursor) qs.set('cursor', params.cursor);

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations?${qs.toString()}`,
      { signal, ...options }
    );
    return validateGenerationPage(data);
  },

  /**
   * Retrieve exact DiagramSpec.
   */
  async getDiagramSpec(versionId, template, generationId, { projectId, signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!projectId) throw new Error('projectId is required');

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/spec?project_id=${encodeURIComponent(projectId)}`,
      { signal, ...options }
    );
    return validateDiagramSpec(data);
  },

  /**
   * Retrieve exact LayoutSpec.
   */
  async getDiagramLayout(versionId, template, generationId, { projectId, signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!projectId) throw new Error('projectId is required');

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/layout?project_id=${encodeURIComponent(projectId)}`,
      { signal, ...options }
    );
    return validateLayoutSpec(data);
  },

  /**
   * Post transient view request to derive focused/collapsed geometry.
   */
  async viewDiagram(versionId, template, generationId, body, { projectId, signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!projectId) throw new Error('projectId is required');

    const data = await apiClient.post(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/view?project_id=${encodeURIComponent(projectId)}`,
      body,
      { signal, ...options }
    );
    return validateDiagramViewResponse(data);
  },

  /**
   * Retrieve paginated members of a group or entity.
   */
  async getDiagramMembers(versionId, template, generationId, params = {}, { signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!params.projectId) throw new Error('projectId is required');

    const qs = new URLSearchParams({ project_id: params.projectId });
    if (params.group_id) qs.set('group_id', params.group_id);
    if (params.entity_id) qs.set('entity_id', params.entity_id);
    if (params.limit) qs.set('limit', String(params.limit));
    if (params.cursor) qs.set('cursor', params.cursor);

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/members?${qs.toString()}`,
      { signal, ...options }
    );
    return validateMemberPage(data);
  },

  /**
   * Export PreparedDiagram JSON.
   */
  async exportDiagramJson(versionId, template, generationId, { projectId, signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!projectId) throw new Error('projectId is required');

    const data = await apiClient.get(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/export?project_id=${encodeURIComponent(projectId)}&format=json`,
      { signal, maxBytes: 67108864, ...options }
    );
    return validatePreparedDiagram(data);
  },

  /**
   * Export diagram as SVG download.
   */
  async exportDiagramSvg(versionId, template, generationId, { projectId, signal, ...options } = {}) {
    if (!versionId || !template || !generationId) throw new Error('versionId, template, and generationId are required');
    if (!projectId) throw new Error('projectId is required');

    return apiClient.download(
      `/architecture-versions/${encodeURIComponent(versionId)}/diagrams/${encodeURIComponent(template)}/generations/${encodeURIComponent(generationId)}/export?project_id=${encodeURIComponent(projectId)}&format=svg`,
      {
        expectedMediaType: 'image/svg+xml',
        signal,
        filename: `diagram-${template}-${generationId}.svg`,
        ...options,
      }
    );
  },
};
