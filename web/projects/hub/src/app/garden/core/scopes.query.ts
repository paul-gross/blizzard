import { injectQuery } from '@tanstack/angular-query-experimental';

import {
  listProjectScopeRoutinesApiProjectsProjectScopesSlugRoutinesGet,
  listProjectScopesApiProjectsProjectScopesGet,
  listScopesApiScopesGet,
  type ScopeView,
} from 'fleet/hub-api';
import type { Scope } from './scope.domain';
import { fromScopeView } from './scope.translate';
import { hubScopeRoutinesKey, hubScopesKey, lensedKey } from '../../core/query-keys';
import { type GardenRecordRef, recordProject } from './garden-record.domain';
import { type GardenProjectSelection, injectSelectedProject } from './project-selection';

/**
 * The scope list as {@link Scope}s — every scope, newest first, each marked retired or not. Under a project lens it is
 * that project's scopes (`GET /api/projects/{project}/scopes`); on All it is the tenant's (`GET /api/scopes`). Feeds
 * the gardening run dialog's scope picker and the routines panel's scope list. Scopes change rarely and carry no SSE
 * event of their own, `injectHubRoutinesQuery`'s own standing.
 *
 * `selection` names the project read: the lens (the default), the whole tenant, or one explicit project — the run
 * dialog reads its routine's own.
 */
export function injectHubScopesQuery(selection: () => GardenProjectSelection = () => 'lens') {
  const read = scopesQueryOptions(selection);
  return injectQuery(() => ({ ...read(), select: (wire: ScopeView[]): readonly Scope[] => wire.map(fromScopeView) }));
}

function scopesQueryOptions(selection: () => GardenProjectSelection) {
  const project = injectSelectedProject(selection);
  return () => {
    const lens = project();
    return {
      queryKey: lensedKey(hubScopesKey, lens),
      queryFn: async (): Promise<ScopeView[]> => {
        const { data, error } =
          lens === null
            ? await listScopesApiScopesGet({ throwOnError: false })
            : await listProjectScopesApiProjectsProjectScopesGet({ path: { project: lens }, throwOnError: false });
        if (error) throw error;
        return data ?? [];
      },
    };
  };
}

/**
 * `GET /api/projects/{project}/scopes/{slug}/routines` — every routine id linked to one scope, the reverse of
 * {@link injectHubRoutineScopesQuery}. A slug names a scope only inside its project, so the read goes to the scope's
 * own project, which rides the key; disabled while `scope()` is `null` or names no project, the same rest state that
 * query carries.
 */
export function injectHubScopeRoutinesQuery(scope: () => GardenRecordRef | null) {
  return injectQuery(() => {
    const ref = scope();
    const project = ref?.project ?? null;
    return {
      queryKey: lensedKey(hubScopeRoutinesKey(ref?.slug ?? null), project),
      enabled: ref !== null && project !== null,
      queryFn: async (): Promise<string[]> => {
        const { data, error } = await listProjectScopeRoutinesApiProjectsProjectScopesSlugRoutinesGet({
          path: { project: recordProject(ref!), slug: ref!.slug },
          throwOnError: false,
        });
        if (error) throw error;
        return data ?? [];
      },
    };
  });
}
