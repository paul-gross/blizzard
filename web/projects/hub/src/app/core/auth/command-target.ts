import { type Signal, computed, inject } from '@angular/core';

import type { CommandTarget } from '../hub-command.model';
import { injectMeQuery } from './me.query';
import { TenantContext } from './tenant-context';

/** The hub address the hub gives for itself and the tenant the board acts in, for the commands the board shows. */
export function injectCommandTarget(): Signal<CommandTarget> {
  const me = injectMeQuery();
  const tenant = inject(TenantContext).current;
  return computed(() => ({ hubUrl: me.data()?.public_url ?? null, tenantId: tenant() }));
}
