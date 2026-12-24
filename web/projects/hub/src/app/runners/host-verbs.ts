import { type Signal, computed, signal } from '@angular/core';

import { errorMessage, injectPendingMutationVariables, unlisted } from 'fleet/core';
import { hasPermission, injectMeQuery } from '../core/auth/me.query';
import {
  hostEnrollMutationKey,
  hostRetireMutationKey,
  hostRevokeTokenMutationKey,
} from '../core/mutation-keys';
import type { HostVerbEvent, HostVerbsVm } from './host-verbs.model';
import {
  HostRetireRefused,
  type HostRetireVars,
  injectHostEnrollMutation,
  injectHostRetireMutation,
  injectHostRevokeTokenMutation,
} from './hosts.mutations';

/**
 * The host verbs a runners container owns — retire, revoke-token and enroll —
 * with their pending state, the hub's refusal of an unforced retire, and the token an
 * enroll returned, folded into the {@link HostVerbsVm} the host cards render. Enroll is
 * offered only when the identity holds `runner:add`, retire and revoke-token only with
 * `runner:retire`, each read off `me` as `runner:pause` is.
 *
 * `run` takes a confirmed {@link HostVerbEvent}; a failure is handed to `onError`, the
 * container's own error slot. The enrolled token lives only in this signal, cleared on
 * dismiss, and is never written to a query cache.
 */
export function injectHostVerbs(onError: (message: string | null) => void): {
  readonly vm: Signal<HostVerbsVm>;
  readonly run: (event: HostVerbEvent) => void;
} {
  const meQuery = injectMeQuery();
  const retire = injectHostRetireMutation();
  const revokeToken = injectHostRevokeTokenMutation();
  const enroll = injectHostEnrollMutation();

  const pendingRetires = injectPendingMutationVariables<HostRetireVars>(hostRetireMutationKey);
  const pendingRevokes = injectPendingMutationVariables<string>(hostRevokeTokenMutationKey);
  const pendingEnrolls = injectPendingMutationVariables<string>(hostEnrollMutationKey);

  const refusal = signal<HostVerbsVm['refusal']>(null);
  const enrolled = signal<HostVerbsVm['enrolled']>(null);

  const vm = computed<HostVerbsVm>(() => ({
    canAdd: hasPermission(meQuery.data(), 'runner:add'),
    canRetire: hasPermission(meQuery.data(), 'runner:retire'),
    pendingHostIds: [
      ...pendingRetires().map((vars) => vars.hostId),
      ...pendingRevokes(),
      ...pendingEnrolls(),
    ],
    refusal: refusal(),
    enrolled: enrolled(),
  }));

  function run(event: HostVerbEvent): void {
    onError(null);
    refusal.set(null);
    switch (event.kind) {
      case 'dismiss':
        enrolled.set(null);
        return;
      case 'retire':
        retire.mutate(
          { hostId: event.hostId, force: event.force },
          {
            onError: (error) =>
              error instanceof HostRetireRefused
                ? refusal.set({ hostId: event.hostId, message: errorMessage(error.body, 'The hub refused the retire.') })
                : onError(errorMessage(error, 'Retire failed.')),
          },
        );
        return;
      case 'revoke-token':
        revokeToken.mutate(event.hostId, {
          onError: (error) => onError(errorMessage(error, 'Token revocation failed.')),
        });
        return;
      case 'enroll':
        enroll.mutate(event.hostId, {
          onSuccess: (token) => {
            enrolled.set({ hostId: event.hostId, token });
            enroll.reset();
          },
          onError: (error) => onError(errorMessage(error, 'Enroll failed.')),
        });
        return;
      default:
        unlisted(event);
        return;
    }
  }

  return { vm, run };
}
