import React, { useEffect, useMemo, useState } from 'react';
import { architectureService } from '../../services/architectureService.js';
import {
  classifyGroup,
  extractVisualEdges,
  formatKindLabel,
  safeDisplayName,
  safeSourcePath,
  summarizeEvidence,
} from './inspectorUtils.js';

export function DiagramGroupInspector({
  group,
  spec,
  members,
  membersBusy,
  versionId,
  projectId,
  onClose,
  onBack = null,
  backLabel = 'Back',
  onLoadMore,
  onSelectChildGroup = null,
  onInspectMember = null,
}) {
  const [containerEntity, setContainerEntity] = useState(null);
  const [containerEvidence, setContainerEvidence] = useState(null);
  const [detailsById, setDetailsById] = useState({});
  const [evidenceById, setEvidenceById] = useState({});
  const [detailErrors, setDetailErrors] = useState({});
  const [searchTerm, setSearchTerm] = useState('');
  const [kindFilter, setKindFilter] = useState('all');

  const effectiveVersionId = versionId || spec?.scope?.architecture_version_id || null;
  const effectiveProjectId = projectId || spec?.scope?.project_id || null;
  const groupRole = classifyGroup(group);
  const isUnconnected = groupRole === 'unconnected_declarations';
  const isAppBoundary = groupRole === 'application_boundary';

  const parentGroup = useMemo(() => {
    if (!group?.parent_group_id || !spec?.groups) return null;
    return spec.groups.find((g) => g.id === group.parent_group_id) || null;
  }, [group, spec]);

  const childGroups = useMemo(() => {
    if (!group?.id || !spec?.groups) return [];
    return spec.groups.filter((g) => g.parent_group_id === group.id);
  }, [group, spec]);

  const { incoming: incomingEdges, outgoing: outgoingEdges } = useMemo(
    () => extractVisualEdges(group?.id, spec),
    [group?.id, spec]
  );

  useEffect(() => {
    setContainerEntity(null);
    setContainerEvidence(null);
    setDetailsById({});
    setEvidenceById({});
    setDetailErrors({});
    setSearchTerm('');
    setKindFilter('all');
  }, [group?.id, effectiveVersionId]);

  // Fetch canonical entity + evidence for application boundary containers.
  useEffect(() => {
    const containerId = group?.container?.id;
    if (!containerId || !effectiveVersionId || !effectiveProjectId) return undefined;
    const controller = new AbortController();

    architectureService
      .getEntity(effectiveVersionId, containerId, {
        projectId: effectiveProjectId,
        signal: controller.signal,
      })
      .then((res) => {
        if (!controller.signal.aborted) setContainerEntity(res);
      })
      .catch(() => {});

    architectureService
      .listEvidence(effectiveVersionId, {
        projectId: effectiveProjectId,
        entityId: containerId,
        limit: 50,
        signal: controller.signal,
      })
      .then((res) => {
        if (!controller.signal.aborted) setContainerEvidence(res);
      })
      .catch(() => {});

    return () => controller.abort();
  }, [group?.container?.id, effectiveVersionId, effectiveProjectId]);

  // Enrich loaded member records with exact-version entity details and evidence availability.
  useEffect(() => {
    const items = members?.items || [];
    if (!items.length || !effectiveVersionId || !effectiveProjectId) return undefined;
    const controller = new AbortController();
    const pendingIds = items
      .map((item) => item.record?.id)
      .filter((id) => id && !detailsById[id] && !detailErrors[id]);
    if (!pendingIds.length) return undefined;

    Promise.all(
      pendingIds.map(async (entityId) => {
        try {
          const [entityRes, evRes] = await Promise.all([
            architectureService.getEntity(effectiveVersionId, entityId, {
              projectId: effectiveProjectId,
              signal: controller.signal,
            }),
            architectureService
              .listEvidence(effectiveVersionId, {
                projectId: effectiveProjectId,
                entityId,
                limit: 50,
                signal: controller.signal,
              })
              .catch(() => null),
          ]);
          if (controller.signal.aborted) return;
          setDetailsById((prev) => ({ ...prev, [entityId]: entityRes }));
          setEvidenceById((prev) => ({ ...prev, [entityId]: evRes }));
        } catch (err) {
          if (!controller.signal.aborted) {
            setDetailErrors((prev) => ({
              ...prev,
              [entityId]: err?.message || 'Detail unavailable',
            }));
          }
        }
      })
    );
    return () => controller.abort();
  }, [members, effectiveVersionId, effectiveProjectId]);

  const items = members?.items || [];
  const availableKinds = useMemo(() => {
    const set = new Set();
    for (const item of items) {
      const k = detailsById[item.record?.id]?.kind;
      if (k) set.add(k);
    }
    return [...set].sort();
  }, [items, detailsById]);

  const filteredItems = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return items.filter((item) => {
      const id = item.record?.id;
      const entity = id ? detailsById[id] : null;
      if (kindFilter !== 'all' && entity?.kind !== kindFilter) return false;
      if (!q) return true;
      const name = safeDisplayName(entity, item.record?.logical_id).toLowerCase();
      const srcPath = (safeSourcePath(entity) || '').toLowerCase();
      const kind = (entity?.kind || '').toLowerCase();
      return name.includes(q) || srcPath.includes(q) || kind.includes(q);
    });
  }, [items, detailsById, searchTerm, kindFilter]);

  if (!group) return null;

  const groupTitle = isUnconnected
    ? 'Unconnected declarations'
    : safeDisplayName(containerEntity, group.container?.logical_id, group.label);
  const memberCount = group.membership_count ?? members?.total ?? items.length;
  const containerMd = containerEntity?.metadata || {};
  const containerTech =
    containerEntity?.technology || containerEntity?.framework || containerMd.framework || containerMd.technology || null;
  const containerPath = safeSourcePath(containerEntity);
  const containerEvSummary = isAppBoundary
    ? summarizeEvidence(containerEvidence, containerEntity?.evidence_ids?.length ?? null)
    : null;

  const groupTypeLabel = isUnconnected
    ? 'Presentation group'
    : isAppBoundary
      ? 'Application boundary'
      : groupRole === 'presentation_container'
        ? 'Presentation container'
        : 'Component summary group';

  return (
    <aside
      className="ss-diagram-inspector"
      aria-label={isUnconnected ? 'Unconnected declarations inspector' : `${groupTitle} inspector`}
    >
      <div className="ss-diagram-heading">
        {onBack ? (
          <button type="button" onClick={onBack} aria-label={backLabel}>
            ← {backLabel}
          </button>
        ) : parentGroup && onSelectChildGroup ? (
          <button
            type="button"
            onClick={() => onSelectChildGroup(parentGroup)}
            aria-label={`Back to ${parentGroup.label}`}
          >
            ← {parentGroup.label}
          </button>
        ) : (
          <span className="ss-diagram-muted">Group overview</span>
        )}
        <button type="button" onClick={onClose} aria-label="Close inspector">
          ×
        </button>
      </div>

      <h3 className="ss-inspector-title">{groupTitle}</h3>
      <p className="ss-inspector-badges">
        {isAppBoundary && containerEntity?.kind && (
          <span className="ss-inspector-badge">{formatKindLabel(containerEntity.kind)}</span>
        )}
        {isAppBoundary && containerEntity?.status && (
          <span className="ss-inspector-badge ss-inspector-badge-status">{containerEntity.status}</span>
        )}
        <span className="ss-inspector-badge">{memberCount} members</span>
      </p>

      {isUnconnected && (
        <p className="ss-diagram-muted">
          These declarations were identified in the repository, but no architectural relationships have been
          established for this group in the selected Architecture Version.
        </p>
      )}
      {groupRole === 'presentation_container' && (
        <p className="ss-diagram-muted">
          This is a presentation-only container with no canonical entity identity or retained member records in this view.
        </p>
      )}

      <dl className="ss-inspector-dl">
        <dt>Group type</dt>
        <dd>{groupTypeLabel}</dd>
        <dt>Members</dt>
        <dd>{memberCount}</dd>
        {isAppBoundary && (
          <>
            <dt>Nested groups</dt>
            <dd>{childGroups.length}</dd>
          </>
        )}
        {parentGroup && (
          <>
            <dt>Parent boundary</dt>
            <dd>{parentGroup.label}</dd>
          </>
        )}
        {containerTech && (
          <>
            <dt>Technology</dt>
            <dd>{String(containerTech)}</dd>
          </>
        )}
        {containerPath && (
          <>
            <dt>Source path</dt>
            <dd><code>{containerPath}</code></dd>
          </>
        )}
        <dt>Associated relationships</dt>
        <dd>
          {incomingEdges.length + outgoingEdges.length}
          {incomingEdges.length + outgoingEdges.length > 0 &&
            ` (${incomingEdges.length} incoming, ${outgoingEdges.length} outgoing)`}
        </dd>
        {containerEvSummary && (
          <>
            <dt>Evidence</dt>
            <dd>{containerEvSummary.label}</dd>
          </>
        )}
        {effectiveVersionId && (
          <>
            <dt>Architecture Version</dt>
            <dd><code>{effectiveVersionId}</code></dd>
          </>
        )}
      </dl>

      {childGroups.length > 0 && (
        <section className="ss-inspector-section" aria-label="Application hierarchy">
          <h4>Internal structure ({childGroups.length} groups)</h4>
          <ul className="ss-inspector-list">
            {childGroups.map((child) => (
              <li key={child.id} className="ss-inspector-item">
                <div className="ss-inspector-item-head">
                  <strong>{child.label}</strong>
                  <span className="ss-diagram-muted">{child.membership_count}</span>
                </div>
                {onSelectChildGroup && (
                  <button
                    type="button"
                    className="ss-inspector-link-btn"
                    onClick={() => onSelectChildGroup(child)}
                  >
                    Inspect group
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {groupRole !== 'presentation_container' && (
        <section className="ss-inspector-section" aria-label="Group members">
          <h4>Members ({memberCount})</h4>

          {items.length > 5 && (
            <div className="ss-inspector-filters">
              <input
                type="search"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                placeholder="Filter loaded members..."
                aria-label="Filter members"
              />
              {availableKinds.length > 1 && (
                <select
                  value={kindFilter}
                  onChange={(e) => setKindFilter(e.target.value)}
                  aria-label="Filter by entity kind"
                >
                  <option value="all">All kinds</option>
                  {availableKinds.map((k) => (
                    <option key={k} value={k}>
                      {formatKindLabel(k)}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}

          {membersBusy && !items.length && <p role="status">Loading group members…</p>}
          {!membersBusy && items.length === 0 && (
            <p className="ss-diagram-muted">No canonical members were returned for this group.</p>
          )}
          {items.length > 0 && filteredItems.length === 0 && (
            <p className="ss-diagram-muted">No loaded members match the current filter.</p>
          )}

          <ul className="ss-inspector-list">
            {filteredItems.map((item) => {
              const id = item.record?.id;
              const entity = id ? detailsById[id] : null;
              const evRes = id ? evidenceById[id] : null;
              const evSummary = summarizeEvidence(evRes, entity?.evidence_ids?.length ?? null);
              const name = safeDisplayName(entity, item.record?.logical_id);
              const kind = formatKindLabel(entity?.kind || item.record?.record_type);
              const srcPath = safeSourcePath(entity);
              return (
                <li key={`${item.record?.record_type || 'entity'}:${id}`} className="ss-inspector-item">
                  <div className="ss-inspector-item-head">
                    <strong>{name}</strong>
                    <span className="ss-inspector-badge">{kind}</span>
                  </div>
                  {srcPath && <code className="ss-inspector-path">{srcPath}</code>}
                  <div className="ss-inspector-item-meta">
                    <span>Status: {entity?.status || (detailErrors[id] ? 'Unavailable' : 'Loading…')}</span>
                    <span>Evidence: {evSummary.label}</span>
                  </div>
                  {id && onInspectMember && (
                    <button
                      type="button"
                      onClick={() => onInspectMember(id, name, item.record?.logical_id)}
                    >
                      Inspect member
                    </button>
                  )}
                </li>
              );
            })}
          </ul>

          {members && members.total > items.length && (
            <p className="ss-diagram-muted">
              Showing {items.length} of {members.total} canonical members.
            </p>
          )}
          {members?.next_cursor && onLoadMore && (
            <button type="button" disabled={membersBusy} onClick={() => onLoadMore(members.next_cursor)}>
              Load more members
            </button>
          )}
        </section>
      )}

      {group.container?.logical_id && (
        <details className="ss-inspector-advanced">
          <summary>Advanced canonical details</summary>
          <dl className="ss-inspector-dl">
            <dt>Canonical ID</dt>
            <dd><code>{group.container.logical_id}</code></dd>
            <dt>Container UUID</dt>
            <dd><code>{group.container.id}</code></dd>
          </dl>
        </details>
      )}
    </aside>
  );
}
