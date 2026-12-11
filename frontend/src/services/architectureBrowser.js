// Deterministic, evidence-based architectural entity classification and ranking.
// Never infers responsibility from arbitrary repo/product names; uses canonical
// entity kinds, ownership namespaces, relationship topology, and support status.

export const ARCHITECTURE_CATEGORIES = [
  { id: 'applications', label: 'Applications & Boundaries', tier: 'architecture' },
  { id: 'subsystems', label: 'Subsystems & Connected Components', tier: 'architecture' },
  { id: 'controllers_services', label: 'Controllers & Services', tier: 'architecture' },
  { id: 'workers', label: 'Workers & Background Processing', tier: 'architecture' },
  { id: 'data_infra', label: 'Data Access & Infrastructure', tier: 'architecture' },
  { id: 'external', label: 'External Integrations', tier: 'architecture' },
  { id: 'implementation_details', label: 'Implementation Details', tier: 'implementation' },
  { id: 'unclassified', label: 'Unresolved / Unclassified', tier: 'unclassified' },
];

const APP_KINDS = new Set(['application', 'frontend_application']);
const CONTROLLER_SERVICE_KINDS = new Set(['controller', 'service']);
const WORKER_KINDS = new Set(['worker']);
const DATA_INFRA_KINDS = new Set(['database', 'data_repository', 'message_broker', 'queue', 'topic']);
const EXTERNAL_KINDS = new Set(['external_service', 'external_api']);
const HUB_NEIGHBOR_KINDS = new Set([
  'application', 'frontend_application', 'controller', 'service', 'worker',
  'database', 'data_repository', 'message_broker', 'queue', 'topic',
  'external_service', 'external_api',
]);
const SUBSYSTEM_ROLES = new Set(['subsystem', 'pipeline', 'gateway', 'orchestrator']);

function owningNamespace(entity) {
  const ns = entity?.metadata?.application_namespace;
  if (typeof ns === 'string' && ns.trim()) return ns.trim();
  const multi = entity?.metadata?.application_namespaces;
  if (Array.isArray(multi) && multi.length === 1 && typeof multi[0] === 'string') return multi[0];
  return null;
}

export function classifyArchitectureEntities(entities = [], relationships = []) {
  const byLogicalId = new Map();
  for (const entity of entities) {
    if (entity?.logical_id) byLogicalId.set(entity.logical_id, entity);
  }

  const stats = new Map();
  const ensureStat = id => {
    if (!stats.has(id)) {
      stats.set(id, {
        inCount: 0,
        outCount: 0,
        relKinds: new Set(),
        crossBoundaryCount: 0,
        connectsHub: false,
      });
    }
    return stats.get(id);
  };

  for (const rel of relationships) {
    const src = byLogicalId.get(rel.source_logical_id);
    const tgt = byLogicalId.get(rel.target_logical_id);
    const srcStat = ensureStat(rel.source_logical_id);
    const tgtStat = ensureStat(rel.target_logical_id);
    srcStat.outCount += 1;
    tgtStat.inCount += 1;
    if (rel.kind) {
      srcStat.relKinds.add(rel.kind);
      tgtStat.relKinds.add(rel.kind);
    }
    const srcNs = src ? owningNamespace(src) : null;
    const tgtNs = tgt ? owningNamespace(tgt) : null;
    if (srcNs && tgtNs && srcNs !== tgtNs) {
      srcStat.crossBoundaryCount += 1;
      tgtStat.crossBoundaryCount += 1;
    }
    if (tgt && HUB_NEIGHBOR_KINDS.has(tgt.kind)) srcStat.connectsHub = true;
    if (src && HUB_NEIGHBOR_KINDS.has(src.kind)) tgtStat.connectsHub = true;
  }

  return entities.map(entity => {
    const st = stats.get(entity.logical_id) || {
      inCount: 0,
      outCount: 0,
      relKinds: new Set(),
      crossBoundaryCount: 0,
      connectsHub: false,
    };
    const totalDegree = st.inCount + st.outCount;
    const owner = owningNamespace(entity);
    const role = entity?.metadata?.architectural_role || null;
    const isUnresolved =
      entity.kind === 'unknown' ||
      entity.status === 'unresolved' ||
      entity?.metadata?.identity_resolution_status === 'unresolved';

    let categoryId = 'implementation_details';
    if (APP_KINDS.has(entity.kind)) {
      categoryId = 'applications';
    } else if (CONTROLLER_SERVICE_KINDS.has(entity.kind)) {
      categoryId = 'controllers_services';
    } else if (WORKER_KINDS.has(entity.kind)) {
      categoryId = 'workers';
    } else if (DATA_INFRA_KINDS.has(entity.kind)) {
      categoryId = isUnresolved ? 'unclassified' : 'data_infra';
    } else if (EXTERNAL_KINDS.has(entity.kind)) {
      categoryId = isUnresolved ? 'unclassified' : 'external';
    } else if (isUnresolved || (!owner && entity.kind !== 'library' && entity.kind !== 'configuration_component')) {
      categoryId = 'unclassified';
    } else if (
      (entity.kind === 'component' || entity.kind === 'module') &&
      (st.crossBoundaryCount > 0 || (st.connectsHub && totalDegree >= 2) || SUBSYSTEM_ROLES.has(role))
    ) {
      categoryId = 'subsystems';
    }

    const catMeta = ARCHITECTURE_CATEGORIES.find(c => c.id === categoryId) || ARCHITECTURE_CATEGORIES[6];
    const reasons = [];
    if (APP_KINDS.has(entity.kind)) reasons.push('Application boundary');
    else if (CONTROLLER_SERVICE_KINDS.has(entity.kind)) reasons.push(`Architectural ${entity.kind}`);
    else if (WORKER_KINDS.has(entity.kind)) reasons.push('Background worker');
    else if (DATA_INFRA_KINDS.has(entity.kind)) reasons.push('Data or messaging infrastructure');
    else if (EXTERNAL_KINDS.has(entity.kind)) reasons.push('External integration');
    if (st.crossBoundaryCount > 0) reasons.push(`${st.crossBoundaryCount} cross-boundary`);
    if (st.relKinds.size > 1) reasons.push(`${st.relKinds.size} relationship kinds`);
    if (isUnresolved) reasons.push('Unresolved identity or ownership');
    else if (!owner && categoryId === 'unclassified') reasons.push('No established application ownership');
    if (!reasons.length && totalDegree === 0) reasons.push('Isolated implementation element');

    const basePriority = {
      applications: 1000,
      controllers_services: 700,
      workers: 650,
      data_infra: 600,
      external: 580,
      subsystems: 550,
      unclassified: 200,
      implementation_details: 100,
    }[categoryId] || 100;

    const relevanceScore =
      basePriority +
      st.crossBoundaryCount * 40 +
      (st.connectsHub ? 25 : 0) +
      st.relKinds.size * 15 +
      Math.min(totalDegree, 50) * 3;

    const summaryParts = [];
    if (st.inCount > 0) summaryParts.push(`${st.inCount} incoming`);
    if (st.outCount > 0) summaryParts.push(`${st.outCount} outgoing`);
    if (st.crossBoundaryCount > 0) summaryParts.push(`${st.crossBoundaryCount} cross-boundary`);
    const relationshipSummary = summaryParts.length ? summaryParts.join(' · ') : 'No recorded relationships';

    return {
      ...entity,
      categoryId,
      relevanceTier: catMeta.tier,
      relevanceScore,
      relevanceReasons: reasons,
      owningApp: owner,
      inCount: st.inCount,
      outCount: st.outCount,
      totalDegree,
      crossBoundaryCount: st.crossBoundaryCount,
      relationshipSummary,
    };
  }).sort((a, b) => b.relevanceScore - a.relevanceScore || a.name.localeCompare(b.name));
}

export function filterClassifiedEntities(items, { search = '', category = 'all', kind = 'all', application = 'all' } = {}) {
  const q = search.trim().toLowerCase();
  return items.filter(item => {
    if (category !== 'all' && item.categoryId !== category) return false;
    if (kind !== 'all' && item.kind !== kind) return false;
    if (application !== 'all' && (item.owningApp || '__unscoped__') !== application) return false;
    if (q) {
      const hay = `${item.name} ${item.kind} ${item.owningApp || ''} ${item.metadata?.qualified_name || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export const APP_OWNED_GROUPS = [
  { id: 'services', label: 'Services', kinds: new Set(['service']) },
  { id: 'controllers', label: 'Controllers', kinds: new Set(['controller']) },
  { id: 'workers', label: 'Workers', kinds: new Set(['worker']) },
  { id: 'repositories', label: 'Repositories', kinds: new Set(['data_repository']) },
  { id: 'subsystems', label: 'Relevant Modules & Subsystems', kinds: new Set(['component', 'module']) },
  { id: 'details', label: 'Implementation Details', kinds: new Set(['endpoint', 'library', 'configuration_component', 'component', 'module']) },
];

export function buildProgressiveArchitectureView(classifiedItems = []) {
  const apps = classifiedItems.filter(item => item.categoryId === 'applications');
  const infraAndExternal = classifiedItems.filter(
    item => item.categoryId === 'data_infra' || item.categoryId === 'external',
  );
  const highImpactWorkersAndServices = classifiedItems.filter(
    item =>
      (item.categoryId === 'controllers_services' && item.kind === 'service' && (item.crossBoundaryCount > 0 || item.totalDegree >= 3)) ||
      (item.categoryId === 'workers' && (item.crossBoundaryCount > 0 || item.totalDegree >= 1)),
  );
  const unclassified = classifiedItems.filter(item => item.categoryId === 'unclassified');

  const appTrees = apps.map(app => {
    const owned = classifiedItems.filter(
      item => item.id !== app.id && item.owningApp && app.owningApp && item.owningApp === app.owningApp,
    );
    const groups = [];
    for (const grp of APP_OWNED_GROUPS) {
      const members = owned.filter(item => {
        if (grp.id === 'subsystems') return item.categoryId === 'subsystems';
        if (grp.id === 'details') return item.categoryId === 'implementation_details';
        return grp.kinds.has(item.kind) && item.categoryId !== 'subsystems' && item.categoryId !== 'implementation_details';
      });
      if (members.length > 0) {
        groups.push({ id: grp.id, label: grp.label, items: members });
      }
    }
    return {
      app,
      ownedCount: owned.length,
      groups,
    };
  });

  const knownApps = new Set(apps.map(a => a.owningApp).filter(Boolean));
  const orphanedOrShared = classifiedItems.filter(
    item =>
      item.categoryId !== 'applications' &&
      item.categoryId !== 'data_infra' &&
      item.categoryId !== 'external' &&
      item.categoryId !== 'unclassified' &&
      (!item.owningApp || !knownApps.has(item.owningApp)),
  );

  return {
    appTrees,
    infraAndExternal,
    highImpactWorkersAndServices,
    orphanedOrShared,
    unclassified,
  };
}
