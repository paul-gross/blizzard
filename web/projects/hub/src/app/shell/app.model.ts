import { type BrowserConnection, browserConnectionLabel, errorMessage } from 'fleet/shell';

import type { Membership, Session, TenantResolution } from '../core/auth/session.domain';
import { viewOf } from '../core/project-lens';

/** Before initial navigation settles, the address bar is the only completed route. */
export function shellUrl(pendingUrl: string | null, navigated: boolean, routerUrl: string, pathname: string): string {
  return pendingUrl ?? (navigated ? routerUrl : pathname);
}

export function shellView(url: string): string {
  return viewOf(url).split('/')[1];
}

/** The session gate, decided above the shell. */
export type AuthState = 'loading' | 'unauthenticated' | 'no-access' | 'choose' | 'ready';

/** The top-level session gate: `loading` while the identity read is pending, `unauthenticated` without an identity
 * (`tenancy` is `null`), then by the caller's memberships — `no-access` with none, `choose` while several leave the
 * tenant to the person, `ready` once a tenant is selected. Only `ready` renders the shell. */
export function authState(isPending: boolean, tenancy: TenantResolution | null): AuthState {
  if (isPending) return 'loading';
  if (tenancy === null) return 'unauthenticated';
  if (tenancy.kind === 'none') return 'no-access';
  if (tenancy.kind === 'choose') return 'choose';
  return 'ready';
}

/** The tenant `resolve` settles from an identity's memberships, `null` without an identity. */
export function tenancyOf(
  me: Session | null,
  resolve: (tenants: readonly Membership[]) => TenantResolution,
): TenantResolution | null {
  return me === null ? null : resolve(me.tenants);
}

/** The selected tenant's name, empty while none is selected. */
export function selectedTenantName(tenancy: TenantResolution | null): string {
  return tenancy?.kind === 'selected' ? tenancy.tenant.name : '';
}

/** The header's connection label: the shared verdict's, except that `ok` renders the health read's reported status,
 * raw, falling back to `ok` when it names none. */
export function connectionLabel(connection: BrowserConnection, healthStatus: string | undefined): string {
  if (connection === 'ok' && healthStatus !== undefined) return healthStatus;
  return browserConnectionLabel(connection);
}

/** The logout failure as the shell renders it, `null` while there is none. */
export function logoutErrorText(error: unknown): string | null {
  return error === null || error === undefined ? null : errorMessage(error, 'Log out failed');
}
