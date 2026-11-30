import { inject } from '@angular/core';
import { QueryClient, injectMutation } from '@tanstack/angular-query-experimental';

import {
  type CadenceEditRequest,
  editCadenceApiCadencesCadenceIdPatch,
} from 'fleet/hub-api';
import { editCadenceMutationKey } from '../../core/mutation-keys';
import { hubCadenceErrandsKey, hubCadencesKey } from '../core/cadences.query';
import { hubRoutinesKey } from '../../core/query-keys';

/** An edit of one cadence, sent against the revision it was read at. A chore edit or remove is an edit whose body
 * carries the whole `chores` list. */
export interface CadenceEditVars {
  readonly cadenceId: string;
  readonly revision: number;
  readonly body: CadenceEditRequest;
}

/**
 * `PATCH /api/cadences/{cadence_id}` with `If-Match: <revision>`, so an edit made against a stale read is refused
 * with a 409 rather than overwriting a concurrent one. Settles on the refetch of the cadence list and that cadence's
 * errands.
 */
export function injectEditCadenceMutation() {
  const queryClient = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: editCadenceMutationKey,
    mutationFn: async (vars: CadenceEditVars): Promise<void> => {
      const { error } = await editCadenceApiCadencesCadenceIdPatch({
        path: { cadence_id: vars.cadenceId },
        headers: { 'if-match': vars.revision },
        body: vars.body,
        throwOnError: false,
      });
      if (error) throw error;
    },
    onSettled: (_data, _error, vars) =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: hubCadencesKey }),
        queryClient.invalidateQueries({ queryKey: hubCadenceErrandsKey(vars.cadenceId) }),
        queryClient.invalidateQueries({ queryKey: hubRoutinesKey }),
      ]),
  }));
}
