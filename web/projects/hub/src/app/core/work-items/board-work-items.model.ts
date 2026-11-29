/** How many chunks one batch of the board's work-items read names. */
export const WORK_ITEMS_BATCH_SIZE = 16;

/** The middle of a successful read's hold, and how long the board reuses the chunk dock's own read: titles rarely
 * move, and each read can reach an external forge. */
export const WORK_ITEMS_HOLD_MS = 60 * 60_000;
/** How far either side of {@link WORK_ITEMS_HOLD_MS} one chunk's hold may fall, so a board's chunks do not all
 * expire together. */
export const WORK_ITEMS_HOLD_JITTER_MS = 15 * 60_000;
/** The longest any hold runs. */
export const WORK_ITEMS_MAX_HOLD_MS = WORK_ITEMS_HOLD_MS + WORK_ITEMS_HOLD_JITTER_MS;
/** How long a failed read is held before it is tried again. */
export const WORK_ITEMS_FAILURE_HOLD_MS = 2 * 60_000;
/** How often an open board looks for expired holds. */
export const WORK_ITEMS_RECHECK_MS = 60_000;

/** When a read that succeeded at `now` expires, `draw` in `[0, 1)` placing it within the jitter. */
export function successExpiry(now: number, draw: number): number {
  return now + WORK_ITEMS_HOLD_MS + (2 * draw - 1) * WORK_ITEMS_HOLD_JITTER_MS;
}

/** When a read that failed at `now` expires. */
export function failureExpiry(now: number): number {
  return now + WORK_ITEMS_FAILURE_HOLD_MS;
}

/** Whether a hold expiring at `expiresAt` still runs at `now`. */
export function stillHeld(expiresAt: number, now: number): boolean {
  return now < expiresAt;
}

/** The board's chunk ids as read batches: each id once, sorted so the batches a board falls
 * into stay put as its lanes reshuffle, {@link WORK_ITEMS_BATCH_SIZE} to a batch. */
export function workItemBatches(
  chunkIds: readonly string[],
): readonly (readonly string[])[] {
  const ids = [...new Set(chunkIds)].sort();
  const batches: string[][] = [];
  for (let start = 0; start < ids.length; start += WORK_ITEMS_BATCH_SIZE) {
    batches.push(ids.slice(start, start + WORK_ITEMS_BATCH_SIZE));
  }
  return batches;
}

/** Every answered batch's work items in one map by chunk id; a batch still reading adds nothing. */
export function mergeWorkItemBatches<T>(
  batches: readonly (ReadonlyMap<string, T> | undefined)[],
): ReadonlyMap<string, T> {
  const merged = new Map<string, T>();
  for (const batch of batches) {
    for (const [chunkId, view] of batch ?? []) merged.set(chunkId, view);
  }
  return merged;
}

/** The `requested` chunks' answers: each the later read of the one in `next` and the one it held in `previous` — so a
 * chunk whose batch has not answered yet keeps what it showed, and a batch the cache still holds from before never
 * brings back an older read. */
export function carryAnswers<T extends { readonly readAt: number }>(
  previous: ReadonlyMap<string, T>,
  next: ReadonlyMap<string, T>,
  requested: readonly string[],
): ReadonlyMap<string, T> {
  const carried = new Map<string, T>();
  for (const chunkId of requested) {
    const fresh = next.get(chunkId);
    const held = previous.get(chunkId);
    const answer = fresh === undefined || (held !== undefined && held.readAt > fresh.readAt) ? held : fresh;
    if (answer !== undefined) carried.set(chunkId, answer);
  }
  return carried;
}

/** `next` with every entry whose content is unchanged held as `previous`'s own object, and `previous` itself where no
 * entry changed, came, or went. Entries are plain data, compared by their serialized form. */
export function keepUnchanged<T>(
  previous: ReadonlyMap<string, T>,
  next: ReadonlyMap<string, T>,
): ReadonlyMap<string, T> {
  const kept = new Map<string, T>();
  let changed = previous.size !== next.size;
  for (const [chunkId, value] of next) {
    const before = previous.get(chunkId);
    const same = before !== undefined && JSON.stringify(before) === JSON.stringify(value);
    kept.set(chunkId, same ? before : value);
    if (!same) changed = true;
  }
  return changed ? kept : previous;
}

/** Whether a chunk's work items, last written at `updatedAt`, are still within a hold of `holdMs`
 * at `now` — by the write's age alone, so a cache invalidation does not shorten it. */
export function withinHold(
  updatedAt: number,
  now: number,
  holdMs: number,
): boolean {
  return updatedAt > 0 && now - updatedAt < holdMs;
}
