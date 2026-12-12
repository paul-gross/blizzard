import { injectQuery } from '@tanstack/angular-query-experimental';

import {
  getRepositoryApiRepositoriesRepositoryGet,
  hubApi,
  listRepositoriesApiRepositoriesGet,
  type RepositorySummary,
} from 'fleet/hub-api';
import { hubChecksKey, hubConfigKey, hubConfigListKey, hubConfigRecordKey } from '../../core/query-keys';
import type { LandingPolicy, Repository } from './repository.domain';
import { fromLandingPolicyNeeds, fromRepositoryChecks, fromRepositorySummary } from './repository.translate';

type LandingPolicyNeedsView = hubApi.LandingPolicyNeedsView;

const NOUN = 'repositories';

/** Effective checks for the selected active repository, idle without a selection. */
export function injectRepositoryChecksQuery(repositoryId: () => string | null) {
  return injectQuery(() => {
    const repository = repositoryId();
    return {
      queryKey: [...hubChecksKey, 'repository', repository],
      enabled: repository !== null,
      select: fromRepositoryChecks,
      queryFn: async () => {
        const { data, error } = await hubApi.getRepositoryChecksApiRepositoriesRepositoryChecksGet({
          path: { repository: repository! },
          throwOnError: false,
        });
        if (error) throw error;
        return data!;
      },
    };
  });
}

function repositoriesOptions(retired: boolean) {
  return {
    queryKey: hubConfigListKey(NOUN, retired),
    queryFn: async (): Promise<RepositorySummary[]> => {
      const { data, error } = await listRepositoriesApiRepositoriesGet({
        query: { include_retired: retired },
        throwOnError: false,
      });
      if (error) throw error;
      return data?.repositories ?? [];
    },
  };
}

/** `GET /api/repositories` — every repository, retired ones too while `includeRetired()` holds, as domain
 * {@link Repository} records. Freshness: `hubConfigKey` (`web/projects/hub/src/app/core/query-keys.ts`). */
export function injectRepositoryListQuery(includeRetired: () => boolean) {
  return injectQuery(() => ({
    ...repositoriesOptions(includeRetired()),
    select: (repositories: RepositorySummary[]): readonly Repository[] => repositories.map(fromRepositorySummary),
  }));
}

/** `GET /api/repositories/{repository}` — one repository by its id or slug, as a domain {@link Repository},
 * at rest while `key()` is `null`. */
export function injectRepositoryRecordQuery(key: () => string | null) {
  return injectQuery(() => {
    const recordName = key();
    return {
      queryKey: hubConfigRecordKey(NOUN, recordName),
      enabled: recordName !== null,
      queryFn: async (): Promise<RepositorySummary> => {
        const { data, error } = await getRepositoryApiRepositoriesRepositoryGet({
          path: { repository: recordName! },
          throwOnError: false,
        });
        if (error) throw error;
        return data!;
      },
      select: fromRepositorySummary,
    };
  });
}

/** `GET /api/config/landing-policies` — every landing policy, in the hub's order, as the policies a form may
 * offer. Freshness: `hubConfigKey` (`web/projects/hub/src/app/core/query-keys.ts`). */
export function injectLandingPolicyChoicesQuery() {
  return injectQuery(() => ({
    queryKey: [...hubConfigKey, 'landing-policies'],
    queryFn: async (): Promise<LandingPolicyNeedsView[]> => {
      const { data, error } = await hubApi.listLandingPoliciesApiConfigLandingPoliciesGet({ throwOnError: false });
      if (error) throw error;
      return data ?? [];
    },
    select: (needs: LandingPolicyNeedsView[]): readonly LandingPolicy[] => fromLandingPolicyNeeds(needs),
  }));
}
