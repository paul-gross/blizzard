import { inject } from '@angular/core';
import { QueryClient, injectMutation } from '@tanstack/angular-query-experimental';

import {
  enableProjectScopeApiProjectsProjectScopesSlugEnablePost,
  retireProjectScopeApiProjectsProjectScopesSlugRetirePost,
} from 'fleet/hub-api';
import { scopeLifecycleMutationKey } from '../../core/mutation-keys';
import { type GardenRecordRef, recordProject } from '../core/garden-record.domain';
import { hubScopesKey } from '../../core/query-keys';

/** Retire or re-enable a scope's reversible brake: a retired scope is
 * excluded from every picker, but its findings stay live, queryable, and attributable
 * throughout — mirrors `GraphLifecycleVars`. */
export interface ScopeLifecycleVars {
  /** The scope, by its own project and slug — never the lens's project. */
  readonly scope: GardenRecordRef;
  /** The revision the confirmation opened on — sent as `If-Match`; `null` sends none. */
  readonly revision: number | null;
  readonly retired: boolean;
}

/**
 * `POST /api/projects/{project}/scopes/{slug}/retire|enable`, inside the scope's own project, with `If-Match: <revision>`
 * when the scope has one — routed by the desired `retired` state
 * (`injectGraphLifecycleMutation`'s own shape), through the generated client
 * (bzh:generated-client). On success it re-reads the scope list.
 */
export function injectScopeLifecycleMutation() {
  const queryClient = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: scopeLifecycleMutationKey,
    mutationFn: async (vars: ScopeLifecycleVars): Promise<void> => {
      const call = vars.retired
        ? retireProjectScopeApiProjectsProjectScopesSlugRetirePost
        : enableProjectScopeApiProjectsProjectScopesSlugEnablePost;
      const { error } = await call({
        path: { project: recordProject(vars.scope), slug: vars.scope.slug },
        ...(vars.revision === null ? {} : { headers: { 'if-match': vars.revision } }),
        body: {},
        throwOnError: false,
      });
      if (error) throw error;
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: hubScopesKey }),
  }));
}
