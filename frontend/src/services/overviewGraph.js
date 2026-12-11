// A presentation-only projection of the validated local C2 spec. Never changes
// canonical identities: boundary edges retain their original member records.
const MAJOR_KINDS = new Set(['application', 'frontend_application', 'service', 'worker', 'database', 'message_broker', 'queue', 'topic', 'external_service', 'external_api']);

function derivePresentationLabel(member, sourceNode, targetNode, edgeLabel, dataFlowDirection) {
  if (dataFlowDirection && member.kind === 'consumes') return 'delivers to consumer';
  if (edgeLabel && edgeLabel !== member.kind.replaceAll('_', ' ') && !['persistence association', 'static invocation', 'static routing'].includes(edgeLabel)) {
    return edgeLabel;
  }
  const tgtName = (targetNode?.label || targetNode?.name || '').toLowerCase();
  const srcKind = sourceNode?.kind || '';
  const tgtKind = targetNode?.kind || '';
  if (member.kind === 'persists_to') {
    if (tgtName.includes('elastic') || tgtName.includes('opensearch') || tgtName.includes('solr')) return 'indexes results';
    return 'writes data';
  }
  if (member.kind === 'produces') return 'enqueues task';
  if (member.kind === 'consumes') return 'consumes from queue';
  if (member.kind === 'calls') return 'invokes';
  if (member.kind === 'routes_to') return 'routes request';
  if (member.kind === 'depends_on' || member.kind === 'connects_to') {
    if ((srcKind === 'application' || srcKind === 'application boundary' || srcKind === 'frontend_application') &&
        (tgtKind === 'application' || tgtKind === 'application boundary')) return 'calls API';
    if (tgtKind === 'database') {
      if (tgtName.includes('elastic') || tgtName.includes('opensearch') || tgtName.includes('solr')) return 'search index';
      return 'database access';
    }
    if (tgtKind === 'external_service' || tgtKind === 'external_api') {
      if (['s3', 'blob', 'bucket', 'storage', 'gcs', 'minio'].some(tok => tgtName.includes(tok))) return 'object storage';
      return 'external service';
    }
    if (tgtKind === 'queue') return 'uses queue';
    if (tgtKind === 'message_broker') return 'broker connection';
    if (tgtKind === 'controller') return 'routes to controller';
    if (tgtKind === 'service') return 'calls service';
    if (tgtKind === 'worker') return 'dispatches worker';
  }
  return edgeLabel || member.kind.replaceAll('_', ' ');
}

function summarizeEdgeMembers(members) {
  const countsByStatus = {};
  const labels = new Set();
  const kinds = new Set();
  for (const member of members) {
    const status = member.status || 'unknown';
    countsByStatus[status] = (countsByStatus[status] || 0) + 1;
    if (member.kind) kinds.add(member.kind.replaceAll('_', ' '));
    if (member._edgeLabel) labels.add(member._edgeLabel);
    else if (member.label) labels.add(member.label);
  }
  const distinctStatuses = Object.keys(countsByStatus);
  const mixedSupport = distinctStatuses.length > 1;
  const rawPrimary = labels.size === 1 ? [...labels][0] : [...kinds].join(', ');
  const shortLabel = rawPrimary.replace(/ \(\d+\)$/, '');
  const label = members.length > 1 ? `${shortLabel} (${members.length})` : shortLabel;
  return { label, shortLabel, memberCount: members.length, countsByStatus, mixedSupport };
}

function projectEdges(edges, resolveSource, resolveTarget, { excludeSelf = true, dataFlowDirection = false, nodesByVisualId = null } = {}) {
  const bundles = new Map();
  const seenGlobalRelIds = new Set();
  let hiddenMembers = 0;
  for (const edge of edges) {
    for (const member of edge.members) {
      const flipConsume = dataFlowDirection && member.kind === 'consumes';
      const rawSource = flipConsume ? edge.target_visual_id : edge.source_visual_id;
      const rawTarget = flipConsume ? edge.source_visual_id : edge.target_visual_id;
      const source = resolveSource(rawSource, edge);
      const target = resolveTarget(rawTarget, edge);
      if (!source || !target || (excludeSelf && source === target)) {
        hiddenMembers += 1;
        continue;
      }
      const relId = member.relationship?.id;
      if (relId) {
        const globalKey = `${source}|${target}|${member.kind}|${relId}`;
        if (seenGlobalRelIds.has(globalKey)) continue;
        seenGlobalRelIds.add(globalKey);
      }
      const statusBucket = member.status === 'conflicting' ? 'conflicting' : 'compatible';
      const key = JSON.stringify([source, target, member.kind, statusBucket]);
      if (!bundles.has(key)) {
        bundles.set(key, { id: key, source_visual_id: source, target_visual_id: target, members: [] });
      }
      const sourceNode = nodesByVisualId?.get(source) || nodesByVisualId?.get(rawSource);
      const targetNode = nodesByVisualId?.get(target) || nodesByVisualId?.get(rawTarget);
      const edgeLabel = derivePresentationLabel(member, sourceNode, targetNode, edge.label, dataFlowDirection);
      bundles.get(key).members.push(edgeLabel ? { ...member, _edgeLabel: edgeLabel } : member);
    }
  }
  const projected = [...bundles.values()].map(bundle => ({
    ...bundle,
    ...summarizeEdgeMembers(bundle.members),
    members: bundle.members.map(({ _edgeLabel, ...rest }) => rest),
  }));
  projected.sort((a, b) => a.id.localeCompare(b.id));
  return { edges: projected, hiddenMembers };
}
const groupLabel = kind => ({ worker: 'Workers', service: 'Services', endpoint: 'Endpoints', module: 'Modules', controller: 'Controllers' })[kind] || `${kind.replaceAll('_', ' ')} items`;

export function buildOverviewGraph(spec, { includeDetails = false, expandKinds = [], structuralGroups = false, isScopedView = false } = {}) {
  const groups = new Map(spec.groups.map(group => [group.id, group]));
  const nodes = new Map();
  const mapped = new Map();
  const applicationBoundaries = new Map();
  const nodesByEntity = new Map(spec.nodes.filter(node => node.entity).map(node => [node.entity.id, node]));
  const kindsByEntity = new Map(spec.nodes.filter(node => node.entity).map(node => [node.entity.id, node.kind]));
  for (const group of spec.groups) {
    if (!group.container) continue;
    const containerKind = kindsByEntity.get(group.container.id);
    // A controller or module may be a C2 container, but it is not thereby an
    // application boundary. When its kind is unavailable preserve the
    // structural group without asserting a technology-specific identity.
    if (containerKind && !['application', 'frontend_application'].includes(containerKind)) continue;
    nodes.set(group.id, { id: group.id, label: group.label, kind: containerKind ? 'application boundary' : 'architecture group', entity: group.container, isBoundary: true });
    if (containerKind) applicationBoundaries.set(group.container.id, group.id);
    mapped.set(group.id, group.id);
  }
  // Component diagrams can retain a recorded nested container rather than
  // merging all of an application's controllers/modules by kind. Only use a
  // real container with visible members and a recorded application ancestor.
  const structuralByEntity = new Map();
  if (structuralGroups) for (const group of spec.groups) {
    if (!group.container || nodes.has(group.id)) continue;
    const container = nodesByEntity.get(group.container.id);
    // Route/module/controller containers are useful in a focused view, but
    // promoting each one into the initial overview swamps the architecture.
    if (!container || !['service', 'component'].includes(container.kind)) continue;
    let ancestor = group.parent_group_id;
    const seen = new Set([group.id]);
    while (ancestor && nodes.get(ancestor)?.kind !== 'application boundary' && !seen.has(ancestor)) {
      seen.add(ancestor);
      ancestor = groups.get(ancestor)?.parent_group_id;
    }
    if (!ancestor || nodes.get(ancestor)?.kind !== 'application boundary' || !spec.nodes.some(node => node.group_id === group.id && node.entity?.id !== group.container.id)) continue;
    nodes.set(group.id, { id: group.id, label: group.label, kind: `${container.kind} group`, boundary: nodes.get(ancestor).label, ownerId: ancestor, entity: group.container, isBoundary: true, members: [] });
    structuralByEntity.set(group.container.id, group.id);
    mapped.set(group.id, group.id);
  }
  const compactLargeScope = isScopedView && spec.nodes.length > 18;
  const activeModules = new Set();
  if (structuralGroups || compactLargeScope) {
    const archKinds = new Set(['controller', 'service', 'worker', 'data_repository', 'database', 'external_service', 'external_api', 'queue', 'message_broker']);
    const kindByVisual = new Map(spec.nodes.map(n => [n.id, n.kind]));
    for (const edge of spec.edges) {
      const sk = kindByVisual.get(edge.source_visual_id);
      const tk = kindByVisual.get(edge.target_visual_id);
      if (sk === 'module' && archKinds.has(tk)) activeModules.add(edge.source_visual_id);
      if (tk === 'module' && archKinds.has(sk)) activeModules.add(edge.target_visual_id);
    }
  }
  for (const node of spec.nodes) {
    // A canonical application can also be represented by its C2 container even
    // when the node itself has no group_id. Resolve both visual identifiers to
    // the same boundary instead of rendering the application twice.
    const boundary = node.entity?.id && applicationBoundaries.get(node.entity.id);
    if (boundary && ['application', 'frontend_application'].includes(node.kind)) {
      mapped.set(node.id, boundary);
      continue;
    }
    const structural = node.entity?.id && structuralByEntity.get(node.entity.id);
    if (structural) {
      nodes.get(structural).members.push(node);
      mapped.set(node.id, structural);
      continue;
    }
    let owner = node.group_id;
    const visited = new Set();
    while (owner && !nodes.has(owner) && !visited.has(owner)) {
      visited.add(owner);
      owner = groups.get(owner)?.parent_group_id;
    }
    if (owner && nodes.get(owner)?.members) {
      nodes.get(owner).members.push(node);
      mapped.set(node.id, owner);
      continue;
    }
    const expandNode = compactLargeScope
      ? (expandKinds.includes(node.kind) || activeModules.has(node.id) || MAJOR_KINDS.has(node.kind) || ['controller', 'service', 'worker', 'data_repository', 'component'].includes(node.kind))
      : (isScopedView || expandKinds.includes(node.kind) || activeModules.has(node.id));
    if (expandNode) {
      nodes.set(node.id, { id: node.id, label: node.name, kind: node.kind, entity: node.entity, ...(owner ? { ownerId: owner } : {}), isBoundary: false });
      mapped.set(node.id, node.id);
      continue;
    }
    const categoryGroup = ['service', 'worker', 'endpoint', 'controller'].includes(node.kind) || (includeDetails && !MAJOR_KINDS.has(node.kind));
    if (owner && nodes.has(owner) && categoryGroup) {
      const label = groupLabel(node.kind);
      const id = JSON.stringify(['kind', owner, node.kind]);
      if (!nodes.has(id)) nodes.set(id, { id, label, kind: `${node.kind} group`, boundary: nodes.get(owner).label, ownerId: owner, isBoundary: true, members: [] });
      nodes.get(id).members.push(node);
      mapped.set(node.id, id);
    } else if (owner && nodes.has(owner) && MAJOR_KINDS.has(node.kind) && node.entity?.id !== nodes.get(owner).entity?.id) {
      nodes.set(node.id, { id: node.id, label: node.name, kind: node.kind, entity: node.entity, ownerId: owner, isBoundary: false });
      mapped.set(node.id, node.id);
    } else if (owner && nodes.has(owner)) mapped.set(node.id, owner);
    else if (includeDetails && !MAJOR_KINDS.has(node.kind)) {
      const id = JSON.stringify(['unscoped-kind', node.kind]);
      if (!nodes.has(id)) nodes.set(id, { id, label: groupLabel(node.kind), kind: `${node.kind} group`, boundary: 'No recorded application boundary', isBoundary: true, members: [] });
      nodes.get(id).members.push(node);
      mapped.set(node.id, id);
    }
    else if (MAJOR_KINDS.has(node.kind)) {
      nodes.set(node.id, { id: node.id, label: node.name, kind: node.kind, entity: node.entity, isBoundary: false });
      mapped.set(node.id, node.id);
    }
  }
  // Edges may address a nested C2 container rather than its visible entity.
  // Resolve it to the same presentation owner, never to a fabricated endpoint.
  for (const group of spec.groups) {
    if (mapped.has(group.id)) continue;
    const containerNode = nodesByEntity.get(group.container?.id);
    let target = containerNode && mapped.get(containerNode.id);
    let parent = group.parent_group_id;
    const visited = new Set();
    while (!target && parent && !visited.has(parent)) {
      visited.add(parent);
      target = mapped.get(parent);
      parent = groups.get(parent)?.parent_group_id;
    }
    if (target) mapped.set(group.id, target);
  }
  const { edges: rawEdges, hiddenMembers: projectedHidden } = projectEdges(
    spec.edges,
    id => mapped.get(id),
    id => mapped.get(id),
    { dataFlowDirection: spec.template === 'data_flow', nodesByVisualId: nodes },
  );
  let edges = rawEdges;
  let hiddenMembers = projectedHidden;
  if (spec.template === 'system_overview') {
    const nodeKinds = new Map([...nodes.values()].map(n => [n.id, n.kind]));
    const queueToBroker = new Set(
      rawEdges
        .filter(e => nodeKinds.get(e.source_visual_id) === 'queue' && nodeKinds.get(e.target_visual_id) === 'message_broker')
        .map(e => e.target_visual_id),
    );
    const appUsesQueueWithBroker = new Set(
      rawEdges
        .filter(e => nodeKinds.get(e.target_visual_id) === 'queue' && e.members.some(m => m.kind === 'produces' || m.kind === 'consumes'))
        .map(e => e.source_visual_id),
    );
    edges = rawEdges.filter(e => {
      const redundant =
        appUsesQueueWithBroker.has(e.source_visual_id) &&
        queueToBroker.has(e.target_visual_id) &&
        e.members.every(m => m.kind === 'depends_on' || m.kind === 'connects_to');
      if (redundant) hiddenMembers += e.members.length;
      return !redundant;
    });
  }
  if (spec.template === 'system_overview' && !includeDetails && edges.length > 0) {
    const connected = new Set();
    for (const e of edges) {
      connected.add(e.source_visual_id);
      connected.add(e.target_visual_id);
    }
    const infraKinds = new Set(['database', 'message_broker', 'queue', 'topic', 'external_service', 'external_api']);
    const disconnectedInfra = [...nodes.values()].filter(n => !n.ownerId && !connected.has(n.id) && infraKinds.has(n.kind));
    if (disconnectedInfra.length >= 1) {
      for (const n of disconnectedInfra) nodes.delete(n.id);
      nodes.set('__unconnected_candidates__', {
        id: '__unconnected_candidates__',
        label: 'Unconnected declarations',
        kind: 'unresolved candidate group',
        boundary: 'No recorded connection',
        isBoundary: true,
        members: disconnectedInfra.map(n => ({ id: n.id, name: n.label, kind: n.kind, entity: n.entity })),
      });
    }
  }
  return { nodes: [...nodes.values()].sort((a, b) => a.id.localeCompare(b.id)), edges, hiddenMembers };
}

// Convert only recorded application ownership into visual compound containers.
// A container replaces its boundary node; recorded edges keep their original
// members and are redirected to that same boundary's visual identifier.
export function compoundOverviewGraph(graph) {
  const boundaries = graph.nodes.filter(node => node.kind === 'application boundary');
  const groups = boundaries.flatMap(boundary => {
    const memberIds = graph.nodes.filter(node => node.ownerId === boundary.id).map(node => node.id);
    return memberIds.length ? [{ id: boundary.id, label: boundary.label, entity: boundary.entity, category: 'application', memberIds }] : [];
  });
  const ids = new Set(groups.map(group => group.id));
  const ownerByMember = new Map();
  for (const group of groups) {
    for (const mid of group.memberIds) ownerByMember.set(mid, group.id);
  }
  const mapEndpoint = (id, otherId) => {
    if (ids.has(id)) return `compound:${id}`;
    const owner = ownerByMember.get(id);
    if (!owner) return id;
    const otherOwner = ids.has(otherId) ? otherId : ownerByMember.get(otherId);
    // Project cross-boundary edges from nested members/groups onto the owning
    // application boundary so one summary edge represents the relationship.
    if (otherOwner !== owner) return `compound:${owner}`;
    return id;
  };
  let hiddenMembers = graph.hiddenMembers;
  const parentEdges = graph.edges.filter(edge => groups.some(group =>
    (edge.source_visual_id === group.id && group.memberIds.includes(edge.target_visual_id)) ||
    (edge.target_visual_id === group.id && group.memberIds.includes(edge.source_visual_id))));
  for (const edge of parentEdges) hiddenMembers += edge.members.length;
  const remaining = graph.edges.filter(edge => !parentEdges.includes(edge));
  const compoundById = new Map([
    ...graph.nodes.map(n => [n.id, n]),
    ...groups.map(g => [`compound:${g.id}`, { ...g, kind: 'application boundary' }]),
  ]);
  const projected = projectEdges(
    remaining,
    (id, edge) => mapEndpoint(id, edge.target_visual_id),
    (id, edge) => mapEndpoint(id, edge.source_visual_id),
    { nodesByVisualId: compoundById },
  );
  return {
    ...graph,
    nodes: graph.nodes.filter(node => !ids.has(node.id)),
    edges: projected.edges,
    compoundGroups: groups,
    hiddenMembers: hiddenMembers + projected.hiddenMembers,
  };
}

// A scoped view retains group members plus cross-boundary connections to
// external targets, using the same deterministic edge-projection algorithm.
export function buildGroupGraph(spec, group) {
  const ids = new Set(group.members.map(node => node.id));
  const nodeMap = new Map(group.members.map(node => [node.id, { id: node.id, label: node.name, kind: node.kind, entity: node.entity }]));
  const specNodesById = new Map((spec.nodes || []).map(node => [node.id, node]));
  const specGroupsById = new Map((spec.groups || []).map(g => [g.id, g]));
  const boundaryIds = new Set();
  const ownerGroupId = group.ownerId || group.id;
  if (ownerGroupId && specGroupsById.has(ownerGroupId)) {
    boundaryIds.add(ownerGroupId);
    const ownerGroup = specGroupsById.get(ownerGroupId);
    if (ownerGroup?.container?.id) {
      for (const n of (spec.nodes || [])) {
        if (n.entity?.id === ownerGroup.container.id) boundaryIds.add(n.id);
      }
    }
  }
  const addExternalNode = id => {
    if (nodeMap.has(id)) return true;
    const specNode = specNodesById.get(id);
    if (specNode) {
      nodeMap.set(id, { id: specNode.id, label: specNode.name, kind: specNode.kind, entity: specNode.entity, isExternalContext: true });
      return true;
    }
    const specGroup = specGroupsById.get(id);
    if (specGroup) {
      nodeMap.set(id, { id: specGroup.id, label: specGroup.label, kind: 'application boundary', entity: specGroup.container, isExternalContext: true });
      return true;
    }
    return false;
  };
  const { edges, hiddenMembers } = projectEdges(
    spec.edges,
    (id, edge) => {
      const other = edge.target_visual_id;
      const inGroup = ids.has(id);
      const otherIn = ids.has(other);
      const isBoundary = boundaryIds.has(id);
      const otherBoundary = boundaryIds.has(other);
      if (inGroup && (otherIn || (!otherBoundary && addExternalNode(other)))) return id;
      if (!inGroup && !isBoundary && otherIn) return addExternalNode(id) ? id : null;
      if (isBoundary && !otherIn && !otherBoundary && addExternalNode(other)) return addExternalNode(id) ? id : null;
      if (!inGroup && !isBoundary && otherBoundary && addExternalNode(other)) return addExternalNode(id) ? id : null;
      return null;
    },
    (id, edge) => {
      const other = edge.source_visual_id;
      const inGroup = ids.has(id);
      const otherIn = ids.has(other);
      const isBoundary = boundaryIds.has(id);
      const otherBoundary = boundaryIds.has(other);
      if (inGroup && (otherIn || (!otherBoundary && addExternalNode(other)))) return id;
      if (!inGroup && !isBoundary && otherIn) return addExternalNode(id) ? id : null;
      if (isBoundary && !otherIn && !otherBoundary && addExternalNode(other)) return addExternalNode(id) ? id : null;
      if (!inGroup && !isBoundary && otherBoundary && addExternalNode(other)) return addExternalNode(id) ? id : null;
      return null;
    },
    { nodesByVisualId: nodeMap },
  );
  return { nodes: [...nodeMap.values()], edges, hiddenMembers };
}
