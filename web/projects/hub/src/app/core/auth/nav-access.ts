import { type Signal, computed } from '@angular/core';

import { injectMeQuery } from './me.query';
import { type NavAccess, navAccess } from './nav-access.model';
import { injectAuthProvidersQuery } from './providers.query';

/**
 * The caller's {@link navAccess}, read from the session and the hub's login providers — the one place `authEnabled`
 * is derived, so the sidebar and the Settings tab row cannot drift apart. A hub answering no providers
 * (`auth.mode = "none"`), or one whose answer is still pending, counts as offering no login.
 */
export function injectNavAccess(): Signal<NavAccess> {
  const meQuery = injectMeQuery();
  const providersQuery = injectAuthProvidersQuery();
  return computed(() => navAccess(meQuery.data(), (providersQuery.data()?.length ?? 0) > 0));
}
