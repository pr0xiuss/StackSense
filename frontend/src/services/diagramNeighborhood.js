/**
 * Deterministic 1-hop canonical neighborhood resolution for interactive diagram highlighting.
 * Uses only canonical visual IDs, entity IDs, group member IDs, and presentation edge members.
 */

export function computeOneHopNeighborhood(spec, layout, { selectedRef = null, selectedGroup = null } = {}) {
  if (!spec || (!selectedRef && !selectedGroup)) return null;

  const edges = layout?.presentation?.edges?.length ? layout.presentation.edges : (spec.edges || []);
  const selectedVisualIds = new Set();
  const targetEntityIds = new Set();

  if (selectedGroup) {
    selectedVisualIds.add(selectedGroup.id);
    for (const mid of selectedGroup.member_entity_ids || []) {
      targetEntityIds.add(mid);
    }
    for (const node of spec.nodes || []) {
      if (node.group_id === selectedGroup.id && node.entity?.id) {
        targetEntityIds.add(node.entity.id);
      }
    }
  } else if (selectedRef) {
    targetEntityIds.add(selectedRef.id);
    for (const node of spec.nodes || []) {
      if (node.entity?.id === selectedRef.id) {
        selectedVisualIds.add(node.id);
      }
    }
  }

  if (selectedVisualIds.size === 0 && targetEntityIds.size === 0) return null;

  const connectedEdgeIds = new Set();
  const neighborVisualIds = new Set(selectedVisualIds);

  for (const edge of edges) {
    const src = edge.source_visual_id || edge.source;
    const tgt = edge.target_visual_id || edge.target;
    const members = edge.canonicalMembers || edge.members || [];
    const directVisualMatch = selectedVisualIds.has(src) || selectedVisualIds.has(tgt);
    const memberEntityMatch = members.some(
      (m) => targetEntityIds.has(m.source?.id) || targetEntityIds.has(m.target?.id)
    );
    if (directVisualMatch || memberEntityMatch) {
      connectedEdgeIds.add(edge.id);
      if (src) neighborVisualIds.add(src);
      if (tgt) neighborVisualIds.add(tgt);
    }
  }

  return {
    selectedVisualIds,
    neighborVisualIds,
    connectedEdgeIds,
  };
}
