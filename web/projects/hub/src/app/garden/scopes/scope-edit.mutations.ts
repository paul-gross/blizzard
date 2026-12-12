import { inject } from '@angular/core';
import { QueryClient, injectMutation } from '@tanstack/angular-query-experimental';

import { editProjectScopeApiProjectsProjectScopesSlugPatch } from 'fleet/hub-api';
import { editScopeMutationKey } from '../../core/mutation-keys';
import { type GardenRecordRef, recordProject } from '../core/garden-record.domain';
import { hubScopesKey } from '../../core/query-keys';

/** Change a scope's stored description in place — never touches its slug. */
export interface ScopeEditVars {
  /** The scope, by its own project and slug — never the lens's project. */
  readonly scope: GardenRecordRef;
  /** The revision the description was read at. */
  readonly revision: number;
  readonly description: string;
}

/**
 * `PATCH /api/projects/{project}/scopes/{slug}` with `{ description }` and `If-Match: <revision>`, inside the scope's
 * own project — through the generated client (bzh:generated-client). An edit made against a stale read is refused with
 * a 409. On settling it re-reads the scope list, since it is every consumer's only scope read today.
 */
export function injectEditScopeMutation() {
  const queryClient = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: editScopeMutationKey,
    mutationFn: async (vars: ScopeEditVars): Promise<void> => {
      const { error } = await editProjectScopeApiProjectsProjectScopesSlugPatch({
        path: { project: recordProject(vars.scope), slug: vars.scope.slug },
        headers: { 'if-match': vars.revision },
        body: { description: vars.description },
        throwOnError: false,
      });
      if (error) throw error;
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: hubScopesKey }),
  }));
}
