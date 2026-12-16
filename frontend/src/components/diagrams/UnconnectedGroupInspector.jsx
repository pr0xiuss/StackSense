import React from 'react';
import { DiagramInspector } from './DiagramInspector.jsx';

/**
 * Compatibility wrapper delegating to the unified DiagramInspector.
 */
export function UnconnectedGroupInspector({
  group,
  spec,
  members,
  membersBusy,
  versionId,
  projectId,
  onClose,
  onLoadMore,
}) {
  return (
    <DiagramInspector
      selectedGroup={group}
      spec={spec}
      members={members}
      membersBusy={membersBusy}
      versionId={versionId}
      projectId={projectId}
      onClose={onClose}
      onRequestMembers={onLoadMore}
    />
  );
}
