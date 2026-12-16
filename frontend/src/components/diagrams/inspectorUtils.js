const SENSITIVE_KEY_PATTERN = /(password|passwd|secret|token|dsn|connection_string|api_key|credential|private_key|raw_env|env_vars)/i;

/**
 * Resolve a human-readable display name for a canonical entity or reference.
 */
export function safeDisplayName(entity, fallbackLogicalId, fallbackLabel) {
  if (entity?.display_name) return entity.display_name;
  if (entity?.name) return entity.name;
  if (fallbackLabel) return fallbackLabel;
  if (typeof fallbackLogicalId === 'string' && fallbackLogicalId.trim()) {
    const tail = fallbackLogicalId.includes('~')
      ? fallbackLogicalId.split('~').pop()
      : fallbackLogicalId.split('/').pop();
    if (tail) {
      try {
        return decodeURIComponent(tail);
      } catch {
        return tail;
      }
    }
  }
  return 'Canonical entity';
}

/**
 * Return a safe repository-relative source path, or null if absent/unsafe.
 */
export function safeSourcePath(entity) {
  const md = entity?.metadata || {};
  const raw = entity?.source_path || md.source_path || md.file_path || md.path || md.declaration_path;
  if (typeof raw !== 'string' || !raw.trim()) return null;
  const trimmed = raw.trim();
  if (trimmed.startsWith('/') || trimmed.includes('..') || /^[a-zA-Z]:\\/.test(trimmed)) return null;
  return trimmed;
}

/**
 * Strip sensitive credential/connection fields from metadata before rendering.
 */
export function redactSafeMetadata(metadata) {
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return {};
  const out = {};
  for (const [key, value] of Object.entries(metadata)) {
    if (SENSITIVE_KEY_PATTERN.test(key)) continue;
    if (typeof value === 'string' && /:\/\/[^/\s:@]+:[^/\s@]+@/.test(value)) continue;
    out[key] = value;
  }
  return out;
}

/**
 * Classify a DiagramSpec group into its inspection role.
 */
export function classifyGroup(group) {
  if (!group) return null;
  if (group.rule === 'presentation_unconnected_v1') return 'unconnected_declarations';
  if (group.kind === 'canonical_container' || group.container) return 'application_boundary';
  if (group.membership_count === 0 && !group.container) return 'presentation_container';
  return 'summary_group';
}

/**
 * Resolve a human-readable label for a visual node or group ID in DiagramSpec.
 */
export function resolveVisualLabel(visualId, spec) {
  if (!visualId || !spec) return visualId || 'Unknown';
  const node = spec.nodes?.find((n) => n.id === visualId);
  if (node) return node.display_name || node.name || safeDisplayName(node.entity, node.entity?.logical_id);
  const group = spec.groups?.find((g) => g.id === visualId);
  if (group) return group.label || 'Group';
  return visualId;
}

/**
 * Extract visual-level incoming and outgoing edges incident to a visual ID in DiagramSpec.
 */
export function extractVisualEdges(visualId, spec) {
  if (!visualId || !spec?.edges) return { incoming: [], outgoing: [] };
  const incoming = [];
  const outgoing = [];
  for (const edge of spec.edges) {
    if (edge.target_visual_id === visualId) incoming.push(edge);
    if (edge.source_visual_id === visualId) outgoing.push(edge);
  }
  return { incoming, outgoing };
}

/**
 * Summarize evidence counts from an architectureService.listEvidence response.
 */
export function summarizeEvidence(evRes, fallbackCount = null) {
  if (evRes && Array.isArray(evRes.items)) {
    const items = evRes.items;
    const total = typeof evRes.total === 'number' ? evRes.total : items.length;
    if (total === 0) {
      return { status: 'none', label: 'None recorded', supporting: 0, conflicting: 0, total: 0 };
    }
    const supporting = items.filter((e) => (e.polarity || 'supporting') === 'supporting').length;
    const conflicting = items.filter((e) => e.polarity === 'conflicting').length;
    const parts = [];
    if (supporting > 0) parts.push(`${supporting} supporting`);
    if (conflicting > 0) parts.push(`${conflicting} conflicting`);
    return {
      status: 'available',
      label: parts.length ? `Available (${parts.join(', ')})` : `Available (${total})`,
      supporting,
      conflicting,
      total,
    };
  }
  if (typeof fallbackCount === 'number') {
    if (fallbackCount === 0) {
      return { status: 'none', label: 'None recorded', supporting: 0, conflicting: 0, total: 0 };
    }
    return {
      status: 'available',
      label: `Available (${fallbackCount})`,
      supporting: fallbackCount,
      conflicting: 0,
      total: fallbackCount,
    };
  }
  return { status: 'unavailable', label: 'Unavailable', supporting: 0, conflicting: 0, total: null };
}

/**
 * Format an entity or relationship kind token into readable label text.
 */
export function formatKindLabel(kind) {
  if (!kind || typeof kind !== 'string') return 'Unknown';
  return kind.replaceAll('_', ' ').toUpperCase();
}
