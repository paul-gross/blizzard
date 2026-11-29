import type { WorkItem } from 'fleet/chunk-detail';

/** The work-item facts a board card uses to label and link its references. */
export interface BoardWorkItems {
  readonly items: readonly Pick<WorkItem, 'source' | 'ref' | 'title' | 'label' | 'web_url' | 'error'>[];
  /** Why the chunk's whole read failed, or `null` where it did not. */
  readonly failure: string | null;
}

/** Whether a chunk's read items count as a failed read: any one of them carries an error. */
export function workItemsReadFailed(items: readonly { readonly error?: string | null }[]): boolean {
  return items.some((item) => !!item.error);
}

/** The work items a set of pointers or read items names, as one comparable value: order and repeats aside. A held read
 * answers for a chunk only while the chunk's pointers still name what it was read for. */
export function workRefsKey(refs: readonly { readonly source: string; readonly ref: string }[]): string {
  return JSON.stringify([...new Set(refs.map(({ source, ref }) => JSON.stringify([source, ref])))].sort());
}
