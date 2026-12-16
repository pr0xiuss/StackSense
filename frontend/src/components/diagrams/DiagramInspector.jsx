import React, { useEffect, useState } from 'react';
import { DiagramEdgeInspector } from './DiagramEdgeInspector.jsx';
import { DiagramEntityDetail } from './DiagramEntityDetail.jsx';
import { DiagramGroupInspector } from './DiagramGroupInspector.jsx';

export function DiagramInspector({
  selection = null,
  selectedGroup = null,
  selectedRelationship = null,
  spec,
  members = null,
  membersBusy = false,
  versionId = null,
  projectId = null,
  onClose,
  onFocus = null,
  onRequestMembers = null,
  onSelectGroup = null,
}) {
  const [navStack, setNavStack] = useState([]);

  // Reset drill-down stack when top-level canvas selection changes.
  useEffect(() => {
    setNavStack([]);
  }, [selection?.id, selectedGroup?.id, selectedRelationship?.id, spec?.diagram_id]);

  const pushEntityNav = (entityId, name, logicalId, backLabel) => {
    if (!entityId) return;
    setNavStack((prev) => [
      ...prev,
      { type: 'entity', entityId, name, logicalId, backLabel: backLabel || 'Back' },
    ]);
  };

  const popNav = () => {
    setNavStack((prev) => prev.slice(0, -1));
  };

  const handleClose = () => {
    setNavStack([]);
    onClose?.();
  };

  const topNav = navStack.length > 0 ? navStack[navStack.length - 1] : null;
  if (topNav?.type === 'entity') {
    const matchedNode = spec?.nodes?.find((n) => n.entity?.id === topNav.entityId) || null;
    const prevBackLabel =
      navStack.length > 1
        ? navStack[navStack.length - 2].name || 'Previous entity'
        : selectedGroup
          ? selectedGroup.label
          : selectedRelationship
            ? 'Relationship'
            : matchedNode?.name || 'Back';
    return (
      <DiagramEntityDetail
        entityId={topNav.entityId}
        initialNode={matchedNode}
        fallbackLogicalId={topNav.logicalId}
        fallbackName={topNav.name}
        spec={spec}
        versionId={versionId}
        projectId={projectId}
        onBack={popNav}
        backLabel={topNav.backLabel || prevBackLabel}
        onClose={handleClose}
        onFocus={onFocus}
        onSelectEntityId={(id, name, logicalId) =>
          pushEntityNav(id, name, logicalId, topNav.name || 'Previous entity')
        }
      />
    );
  }

  if (selectedGroup) {
    return (
      <DiagramGroupInspector
        group={selectedGroup}
        spec={spec}
        members={members}
        membersBusy={membersBusy}
        versionId={versionId}
        projectId={projectId}
        onClose={handleClose}
        onLoadMore={onRequestMembers}
        onSelectChildGroup={(childGroup) => onSelectGroup?.(childGroup)}
        onInspectMember={(id, name, logicalId) =>
          pushEntityNav(
            id,
            name,
            logicalId,
            selectedGroup.rule === 'presentation_unconnected_v1'
              ? 'Back to group'
              : selectedGroup.label
          )
        }
      />
    );
  }

  if (selectedRelationship) {
    return (
      <DiagramEdgeInspector
        edge={selectedRelationship}
        spec={spec}
        onClose={handleClose}
        onSelectEntityId={(id, name, logicalId) =>
          pushEntityNav(id, name, logicalId, 'Relationship')
        }
      />
    );
  }

  const node = selection?.id ? spec?.nodes?.find((n) => n.entity?.id === selection.id) : null;
  if (!node) {
    return (
      <aside className="ss-diagram-inspector">
        <h3>Architecture details</h3>
        <p>Select an element to inspect its canonical status and evidence.</p>
      </aside>
    );
  }

  return (
    <DiagramEntityDetail
      entityId={node.entity.id}
      initialNode={node}
      fallbackLogicalId={node.entity.logical_id}
      fallbackName={node.display_name || node.name}
      spec={spec}
      versionId={versionId}
      projectId={projectId}
      members={members}
      membersBusy={membersBusy}
      onRequestMembers={onRequestMembers}
      onClose={handleClose}
      onFocus={onFocus}
      onSelectEntityId={(id, name, logicalId) =>
        pushEntityNav(id, name, logicalId, node.display_name || node.name)
      }
    />
  );
}
