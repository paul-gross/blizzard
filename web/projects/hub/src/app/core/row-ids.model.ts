/** Each row's `key` id, in list order — the id list a master/detail page opens its first row from. */
export function rowIds<K extends string>(rows: readonly Readonly<Record<K, string>>[], key: K): string[] {
  return rows.map((row) => row[key]);
}
