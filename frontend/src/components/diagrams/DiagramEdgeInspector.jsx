import React, { useMemo, useState } from 'react';
import { formatKindLabel, resolveVisualLabel, safeDisplayName } from './inspectorUtils.js';

export function DiagramEdgeInspector({
  edge,
  spec,
  onClose,
  onSelectEntityId = null,
}) {
  const [expandedMemberId, setExpandedMemberId] = useState(null);

  const relationshipMembers = useMemo(
    () => (edge?.canonicalMembers || edge?.members || []).filter(Boolean),
    [edge]
  );

  if (!edge) return null;

  const sourceLabel = resolveVisualLabel(edge.source_visual_id, spec);
  const targetLabel = resolveVisualLabel(edge.target_visual_id, spec);
  const primaryKind = formatKindLabel(edge.kind || relationshipMembers[0]?.kind);
  const statusSummary = edge.mixed_status
    ? 'Mixed statuses'
    : edge.statuses?.[0]?.status || relationshipMembers[0]?.status || 'recorded';
  const directionText = edge.direction === 'reverse' ? 'target ← source' : 'source → target';
  const isDataFlow = spec?.template === 'data_flow';

  const sourceNode = spec?.nodes?.find((n) => n.id === edge.source_visual_id);
  const targetNode = spec?.nodes?.find((n) => n.id === edge.target_visual_id);

  return (
    <aside className="ss-diagram-inspector" aria-label="Canonical relationship members">
      <div className="ss-diagram-heading">
        <span className="ss-diagram-muted">Relationship details</span>
        <button type="button" onClick={onClose} aria-label="Close inspector">
          ×
        </button>
      </div>

      <h3 className="ss-inspector-title">{edge.label || primaryKind}</h3>
      <p className="ss-inspector-badges">
        <span className="ss-inspector-badge">{primaryKind}</span>
        <span className="ss-inspector-badge ss-inspector-badge-status">{statusSummary}</span>
      </p>

      <dl className="ss-inspector-dl">
        <dt>Source</dt>
        <dd className="ss-inspector-rel-peer">
          <span>{sourceLabel}</span>
          {sourceNode?.entity?.id && onSelectEntityId && (
            <button
              type="button"
              className="ss-inspector-link-btn"
              onClick={() => onSelectEntityId(sourceNode.entity.id, sourceLabel, sourceNode.entity.logical_id)}
            >
              Inspect
            </button>
          )}
        </dd>
        <dt>Target</dt>
        <dd className="ss-inspector-rel-peer">
          <span>{targetLabel}</span>
          {targetNode?.entity?.id && onSelectEntityId && (
            <button
              type="button"
              className="ss-inspector-link-btn"
              onClick={() => onSelectEntityId(targetNode.entity.id, targetLabel, targetNode.entity.logical_id)}
            >
              Inspect
            </button>
          )}
        </dd>
        <dt>Canonical direction</dt>
        <dd>{directionText}</dd>
        <dt>Grouped relationships</dt>
        <dd>{relationshipMembers.length}</dd>
      </dl>

      {isDataFlow && (
        <p className="ss-diagram-muted">
          Data Flow preserves canonical relationship direction; visual routing does not alter underlying source and target ownership.
        </p>
      )}

      {edge.mixed_status && Array.isArray(edge.statuses) && edge.statuses.length > 0 && (
        <div className="ss-inspector-section">
          <h4>Status breakdown</h4>
          <p className="ss-diagram-muted">
            {edge.statuses.map((s) => `${s.status}: ${s.count}`).join(' · ')}
          </p>
        </div>
      )}

      <section className="ss-inspector-section" aria-label="Member relationships">
        <h4>Member relationships ({relationshipMembers.length})</h4>
        <ul className="ss-inspector-list">
          {relationshipMembers.map((member) => {
            const relId = member.relationship?.id || `${member.source?.id}-${member.target?.id}`;
            const memberSrcName = safeDisplayName(null, member.source?.logical_id);
            const memberTgtName = safeDisplayName(null, member.target?.logical_id);
            const isExpanded = expandedMemberId === relId;
            const evidenceList = member.evidence || [];
            return (
              <li key={relId} className="ss-inspector-item">
                <div className="ss-inspector-item-head">
                  <strong>{formatKindLabel(member.kind)}</strong>
                  <span className="ss-diagram-muted">{member.status}</span>
                </div>
                <div className="ss-inspector-member-flow">
                  {memberSrcName} → {memberTgtName}
                </div>
                <div className="ss-inspector-item-meta">
                  <span>{evidenceList.length} evidence reference{evidenceList.length === 1 ? '' : 's'}</span>
                  <button
                    type="button"
                    className="ss-inspector-link-btn"
                    onClick={() => setExpandedMemberId(isExpanded ? null : relId)}
                  >
                    {isExpanded ? 'Hide details' : 'Details'}
                  </button>
                </div>
                {isExpanded && (
                  <div className="ss-inspector-member-detail">
                    <div className="ss-inspector-rel-peer">
                      <span>Source: {memberSrcName}</span>
                      {member.source?.id && onSelectEntityId && (
                        <button
                          type="button"
                          className="ss-inspector-link-btn"
                          onClick={() => onSelectEntityId(member.source.id, memberSrcName, member.source.logical_id)}
                        >
                          Inspect
                        </button>
                      )}
                    </div>
                    <div className="ss-inspector-rel-peer">
                      <span>Target: {memberTgtName}</span>
                      {member.target?.id && onSelectEntityId && (
                        <button
                          type="button"
                          className="ss-inspector-link-btn"
                          onClick={() => onSelectEntityId(member.target.id, memberTgtName, member.target.logical_id)}
                        >
                          Inspect
                        </button>
                      )}
                    </div>
                    {evidenceList.length > 0 && (
                      <details>
                        <summary>Evidence references ({evidenceList.length})</summary>
                        {evidenceList.map((ref) => (
                          <code key={ref.id}>{ref.logical_id}</code>
                        ))}
                      </details>
                    )}
                    <details>
                      <summary>Advanced canonical ID</summary>
                      <code>{member.relationship?.logical_id || relId}</code>
                    </details>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>
    </aside>
  );
}
