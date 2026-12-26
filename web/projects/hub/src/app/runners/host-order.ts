import { computed } from '@angular/core';
import { errorMessage, injectPendingMutationVariables } from 'fleet/core';
import { hasPermission, injectMeQuery } from '../core/auth/me.query';
import { hostMoveMutationKey } from '../core/mutation-keys';
import type { HostMove } from './fleet-page.model';
import { injectHostMoveMutation } from './hosts.mutations';

export function injectHostOrder(report: (message: string | null) => void) {
  const me = injectMeQuery();
  const mutation = injectHostMoveMutation();
  const pending = injectPendingMutationVariables<HostMove>(hostMoveMutationKey);
  const allowed = computed(() => hasPermission(me.data(), 'runner:add'));
  const busy = computed(() => pending().length > 0);
  return {
    allowed,
    busy,
    move(move: HostMove): void {
      if (!allowed() || busy()) return;
      report(null);
      mutation.mutate(move, {
        onError: (error) => report(errorMessage(error, 'Could not move host.')),
      });
    },
  };
}
