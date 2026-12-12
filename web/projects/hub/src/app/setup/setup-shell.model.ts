import { tabCount } from '../core/tab-count';

/** Count records selected by the same keys as their lensed list. */
export function linkedTabCount<T>(
  records: readonly T[] | undefined,
  keyOf: (record: T) => string,
  keys: ReadonlySet<string> | null,
): number | null {
  if (records === undefined) return null;
  return keys === null ? records.length : records.filter((record) => keys.has(keyOf(record))).length;
}

/** Count live urgencies once the shared read answers. */
export function liveUrgencyCount(records: readonly { readonly retired: boolean }[] | undefined): number | null {
  return tabCount(records?.filter((record) => !record.retired));
}
