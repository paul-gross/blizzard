import type { BacklogPeekEntry, QueuePeekEntry } from '../../api/hub';

/** One ready-queue entry, unblocked and unscoped, at whatever chunk and position the caller names. */
export function queuePeekEntry(
  overrides: Pick<QueuePeekEntry, 'chunk_id' | 'position'> & Partial<QueuePeekEntry>,
): QueuePeekEntry {
  return {
    blocked: null,
    blocked_elsewhere: false,
    environments_wanted: 1,
    graph_id: 'gr_build',
    project_id: null,
    project_name: null,
    project_slug: null,
    repository_targets: null,
    shell_node: false,
    urgency: null,
    work_refs: [],
    ...overrides,
  };
}

/** One backlog entry, unblocked and unscoped, at whatever chunk and position the caller names. */
export function backlogPeekEntry(
  overrides: Pick<BacklogPeekEntry, 'chunk_id' | 'position'> & Partial<BacklogPeekEntry>,
): BacklogPeekEntry {
  return {
    blocked: null,
    blocked_elsewhere: false,
    environments_wanted: 1,
    graph_id: 'gr_build',
    project_id: null,
    project_name: null,
    project_slug: null,
    urgency: null,
    work_refs: [],
    ...overrides,
  };
}
