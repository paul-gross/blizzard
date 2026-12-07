/**
 * How long a hub query's cache entry lives past the kernel's own resets, declared on the query as its `meta`. The live
 * updates service and the tenant context read it off each entry, so neither names a feature's key.
 *
 * A `type`, not an `interface`: TanStack reads an interface registered as `queryMeta` as an open record, so a
 * misspelled member would compile.
 */
// eslint-disable-next-line @typescript-eslint/consistent-type-definitions -- an interface would let a misspelled member compile
export type HubCacheLifetime = {
  /** The entry survives a reconnect of the live stream: the reopen does not invalidate it. */
  readonly keepOnReopen?: true;
  /** The entry is removed, not just invalidated, when the tab enters another tenant. */
  readonly removeOnTenantSwitch?: true;
};

declare module '@tanstack/angular-query-experimental' {
  interface Register {
    queryMeta: HubCacheLifetime;
  }
}

/** A cache entry as the lifetime readers see it. */
interface CacheEntry {
  readonly meta: HubCacheLifetime | undefined;
}

/** Whether a reconnect of the live stream invalidates `query`: every entry but one declaring `keepOnReopen`. */
export function invalidatesOnReopen(query: CacheEntry): boolean {
  return query.meta?.keepOnReopen !== true;
}

/** Whether entering another tenant removes `query` outright, rather than invalidating it. */
export function removedOnTenantSwitch(query: CacheEntry): boolean {
  return query.meta?.removeOnTenantSwitch === true;
}
