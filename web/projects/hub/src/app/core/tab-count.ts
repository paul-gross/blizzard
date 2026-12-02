/** How many records a tab holds, `null` while its read has not answered (or is not the actor's to make). */
export function tabCount(records: readonly unknown[] | undefined): number | null {
  if (!Array.isArray(records)) return null;
  return records.length;
}
