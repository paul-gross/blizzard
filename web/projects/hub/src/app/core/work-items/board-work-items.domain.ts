import type { WorkItem } from 'fleet/chunk-detail';

/** The work-item facts a board card uses to label and link its references. */
export interface BoardWorkItems {
  readonly items: readonly Pick<WorkItem, 'source' | 'ref' | 'title' | 'label' | 'web_url' | 'error'>[];
  /** Why the chunk's whole read failed, or `null` where it did not. */
  readonly failure: string | null;
}
