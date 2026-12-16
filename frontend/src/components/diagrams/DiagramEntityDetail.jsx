import React, { useEffect, useMemo, useState } from 'react';
import { architectureService } from '../../services/architectureService.js';
import {
  formatKindLabel,
  redactSafeMetadata,
  safeDisplayName,
  safeSourcePath,
  summarizeEvidence,
} from './inspectorUtils.js';

export function DiagramEntityDetail({
  entityId,
  initialNode = null,
  fallbackLogicalId = null,
  fallbackName = null,
  spec,
  versionId,
  projectId,
  members = null,
  membersBusy = false,
  onRequestMembers = null,
  onBack = null,
  backLabel = 'Back',
  onClose,
  onFocus = null,
  onSelectEntityId = null,
}) {
  const [entity, setEntity] = useState(null);
  const [entityLoading, setEntityLoading] = useState(false);
  const [entityError, setEntityError] = useState(null);

  const [evidenceRes, setEvidenceRes] = useState(null);
  const [evidenceLoading, setEvidenceLoading] = useState(false);

  const [relationships, setRelationships] = useState(null);
  const [relLoading, setRelLoading] = useState(false);
  const [relDisclosedLimit, setRelDisclosedLimit] = useState(null);

  const effectiveVersionId = versionId || spec?.scope?.architecture_version_id || null;
  const effectiveProjectId = projectId || spec?.scope?.project_id || null;

  useEffect(() => {
    setEntity(null);
    setEntityError(null);
    setEvidenceRes(null);
    setRelationships(null);
    setRelDisclosedLimit(null);
  }, [entityId, effectiveVersionId]);

  useEffect(() => {
    if (!entityId || !versionId || !projectId) return undefined;
    const controller = new AbortController();
    setEntityLoading(true);
    setEvidenceLoading(true);
    setRelLoading(true);

    architectureService
      .getEntity(effectiveVersionId, entityId, {
        projectId: effectiveProjectId,
        signal: controller.signal,
      })
      .then((res) => {
        if (!controller.signal.aborted) setEntity(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setEntityError(err?.message || 'Entity details unavailable');
      })
      .finally(() => {
        if (!controller.signal.aborted) setEntityLoading(false);
      });

    architectureService
      .listEvidence(effectiveVersionId, {
        projectId: effectiveProjectId,
        entityId,
        limit: 50,
        signal: controller.signal,
      })
      .then((res) => {
        if (!controller.signal.aborted) setEvidenceRes(res);
      })
      .catch(() => {
        if (!controller.signal.aborted) setEvidenceRes(null);
      })
      .finally(() => {
        if (!controller.signal.aborted) setEvidenceLoading(false);
      });

    architectureService
      .listRelationships(effectiveVersionId, {
        projectId: effectiveProjectId,
        limit: 100,
        offset: 0,
        signal: controller.signal,
      })
      .then((res) => {
        if (controller.signal.aborted) return;
        const all = res?.items || [];
        if (typeof res?.total === 'number' && res.total > all.length) {
          setRelDisclosedLimit(`Showing relationships from first ${all.length} of ${res.total} canonical relationships.`);
        }
        setRelationships({
          incoming: all.filter((r) => r.target_entity_id === entityId),
          outgoing: all.filter((r) => r.source_entity_id === entityId),
        });
      })
      .catch(() => {
        if (!controller.signal.aborted) setRelationships(null);
      })
      .finally(() => {
        if (!controller.signal.aborted) setRelLoading(false);
      });

    return () => controller.abort();
  }, [entityId, versionId, projectId]);

  const title = safeDisplayName(
    entity || initialNode,
    entity?.logical_id || initialNode?.entity?.logical_id || fallbackLogicalId,
    fallbackName
  );
  const kind = formatKindLabel(entity?.kind || initialNode?.kind);
  const status = entity?.status || initialNode?.status || 'Unavailable';
  const md = entity?.metadata || {};
  const technology = entity?.technology || entity?.framework || md.framework || md.technology || null;
  const srcPath = safeSourcePath(entity || initialNode);
  const namespace = initialNode?.namespace?.length
    ? initialNode.namespace.join(' / ')
    : md.application || md.namespace || null;
  const safeMeta = useMemo(() => redactSafeMetadata(md), [md]);

  const specRelMembers = useMemo(() => {
    if (!entityId || !spec?.edges) return { incoming: [], outgoing: [] };
    const incoming = [];
    const outgoing = [];
    for (const edge of spec.edges) {
      for (const m of edge.members || []) {
        if (m.target?.id === entityId) incoming.push(m);
        if (m.source?.id === entityId) outgoing.push(m);
      }
    }
    return { incoming, outgoing };
  }, [entityId, spec]);

  const incoming = relationships ? relationships.incoming : specRelMembers.incoming;
  const outgoing = relationships ? relationships.outgoing : specRelMembers.outgoing;
  const evSummary = summarizeEvidence(
    evidenceRes,
    initialNode?.evidence?.length ?? entity?.evidence_ids?.length ?? null
  );
  const evItems = evidenceRes?.items || [];

  return (
    <aside className="ss-diagram-inspector" aria-label="Selected element">
      <div className="ss-diagram-heading">
        {onBack ? (
          <button
            type="button"
            onClick={onBack}
            aria-label={backLabel === 'Back to group' ? 'Back to group overview' : backLabel}
          >
            ← {backLabel}
          </button>
        ) : (
          <span className="ss-diagram-muted">Entity details</span>
        )}
        <button type="button" onClick={onClose} aria-label="Close inspector">
          ×
        </button>
      </div>

      <h3 className="ss-inspector-title">{title}</h3>
      <p className="ss-inspector-badges">
        <span className="ss-inspector-badge">{kind}</span>
        <span className="ss-inspector-badge ss-inspector-badge-status">{status}</span>
      </p>

      <dl className="ss-inspector-dl">
        {technology && (
          <>
            <dt>Technology</dt>
            <dd>{String(technology)}</dd>
          </>
        )}
        {namespace && (
          <>
            <dt>Application / Namespace</dt>
            <dd>{namespace}</dd>
          </>
        )}
        {srcPath && (
          <>
            <dt>Source path</dt>
            <dd><code>{srcPath}</code></dd>
          </>
        )}
      </dl>

      {entityLoading && <p className="ss-diagram-muted" aria-live="polite">Loading canonical details…</p>}
      {entityError && !initialNode && <p className="ss-diagram-muted">{entityError}</p>}

      {(initialNode || (!versionId && onRequestMembers)) && (
        <div className="ss-diagram-actions">
          {initialNode && onFocus && (
            <button type="button" onClick={() => onFocus(initialNode.id)}>
              Focus on map
            </button>
          )}
          {!versionId && onRequestMembers && (
            <button type="button" disabled={membersBusy} onClick={() => onRequestMembers()}>
              Load evidence ({initialNode?.evidence?.length ?? 0})
            </button>
          )}
        </div>
      )}

      <section className="ss-inspector-section" aria-label="Relationships">
        <h4>Relationships ({incoming.length + outgoing.length})</h4>
        {relLoading && <p className="ss-diagram-muted" aria-live="polite">Checking relationships…</p>}
        {relDisclosedLimit && <p className="ss-diagram-muted">{relDisclosedLimit}</p>}
        {!relLoading && incoming.length === 0 && outgoing.length === 0 && (
          <p className="ss-diagram-muted">
            No architectural relationships are recorded for this entity in the selected Architecture Version.
          </p>
        )}
        {incoming.length > 0 && (
          <div className="ss-inspector-rel-group">
            <strong>Incoming ({incoming.length})</strong>
            <ul className="ss-inspector-list">
              {incoming.map((rel) => {
                const relId = rel.id || rel.relationship?.id;
                const srcId = rel.source_entity_id || rel.source?.id;
                const srcLogical = rel.source_logical_id || rel.source?.logical_id;
                const srcName = safeDisplayName(rel.source_entity || rel.source, srcLogical);
                return (
                  <li key={relId} className="ss-inspector-item">
                    <div className="ss-inspector-item-head">
                      <span>{formatKindLabel(rel.kind)}</span>
                      <span className="ss-diagram-muted">{rel.status}</span>
                    </div>
                    <div className="ss-inspector-rel-peer">
                      <span>From: {srcName}</span>
                      {srcId && onSelectEntityId && (
                        <button
                          type="button"
                          className="ss-inspector-link-btn"
                          onClick={() => onSelectEntityId(srcId, srcName, srcLogical)}
                        >
                          Inspect
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {outgoing.length > 0 && (
          <div className="ss-inspector-rel-group">
            <strong>Outgoing ({outgoing.length})</strong>
            <ul className="ss-inspector-list">
              {outgoing.map((rel) => {
                const relId = rel.id || rel.relationship?.id;
                const tgtId = rel.target_entity_id || rel.target?.id;
                const tgtLogical = rel.target_logical_id || rel.target?.logical_id;
                const tgtName = safeDisplayName(rel.target_entity || rel.target, tgtLogical);
                return (
                  <li key={relId} className="ss-inspector-item">
                    <div className="ss-inspector-item-head">
                      <span>{formatKindLabel(rel.kind)}</span>
                      <span className="ss-diagram-muted">{rel.status}</span>
                    </div>
                    <div className="ss-inspector-rel-peer">
                      <span>To: {tgtName}</span>
                      {tgtId && onSelectEntityId && (
                        <button
                          type="button"
                          className="ss-inspector-link-btn"
                          onClick={() => onSelectEntityId(tgtId, tgtName, tgtLogical)}
                        >
                          Inspect
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </section>

      <section className="ss-inspector-section" aria-label="Evidence">
        <h4>Evidence · {evSummary.label}</h4>
        <p className="ss-diagram-muted">Static evidence, not a runtime assertion.</p>
        {evidenceLoading && <p className="ss-diagram-muted" aria-live="polite">Loading evidence…</p>}
        {!evidenceLoading && evItems.length > 0 && (
          <ul className="ss-inspector-list">
            {evItems.map((ev) => {
              const range = ev.source_range || {};
              const rawPath = range.path || ev.source_path || ev.metadata?.source_path || ev.metadata?.file_path;
              const safePath =
                typeof rawPath === 'string' && rawPath.trim() && !rawPath.startsWith('/') && !rawPath.includes('..')
                  ? rawPath.trim()
                  : null;
              const safeLoc =
                typeof ev.location === 'string' && !ev.location.startsWith('/') && !ev.location.includes('..')
                  ? ev.location
                  : null;
              const startLine = range.start_line ?? ev.line_start;
              const endLine = range.end_line ?? ev.line_end;
              const locDisplay =
                safeLoc ||
                (safePath
                  ? `${safePath}${startLine ? `:${startLine}${endLine && endLine !== startLine ? `-${endLine}` : ''}` : ''}`
                  : null);
              return (
                <li key={ev.id} className="ss-inspector-item">
                  <div className="ss-inspector-item-head">
                    <span>{ev.source_record_type || ev.evidence_type || ev.kind || 'evidence'}</span>
                    <span className="ss-diagram-muted">
                      {ev.strength || 'recorded'} · {ev.polarity || 'supporting'}
                    </span>
                  </div>
                  {locDisplay && <code>{locDisplay}</code>}
                  {ev.producer && <div className="ss-diagram-muted">Producer: {ev.producer}</div>}
                </li>
              );
            })}
          </ul>
        )}
        {!versionId && members?.items?.length > 0 && (
          <ul className="ss-inspector-list">
            {members.items.map((item) => (
              <li key={item.record.id} className="ss-inspector-item">
                <code>{item.record.record_type} · {item.record.id.slice(0, 8)}</code>
                {item.reason && <p className="ss-diagram-muted">{item.reason}</p>}
              </li>
            ))}
          </ul>
        )}
        {!versionId && members && members.total === 0 && <p>No attached evidence.</p>}
        {!versionId && members?.next_cursor && (
          <button type="button" disabled={membersBusy} onClick={() => onRequestMembers(members.next_cursor)}>
            Next evidence page
          </button>
        )}
      </section>

      <details className="ss-inspector-advanced">
        <summary>Advanced canonical details</summary>
        <dl className="ss-inspector-dl">
          <dt>Canonical ID</dt>
          <dd><code>{entity?.logical_id || initialNode?.entity?.logical_id || fallbackLogicalId || 'Unavailable'}</code></dd>
          <dt>Entity UUID</dt>
          <dd><code>{entityId}</code></dd>
          {effectiveVersionId && (
            <>
              <dt>Architecture Version</dt>
              <dd><code>{effectiveVersionId}</code></dd>
            </>
          )}
        </dl>
        {Object.keys(safeMeta).length > 0 && (
          <details>
            <summary>Safe metadata</summary>
            <code>{JSON.stringify(safeMeta, null, 2)}</code>
          </details>
        )}
      </details>
    </aside>
  );
}
