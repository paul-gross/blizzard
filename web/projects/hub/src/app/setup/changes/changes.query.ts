import { type InfiniteData, injectInfiniteQuery } from '@tanstack/angular-query-experimental';

import { type ConfigChangesPage, listChangesApiConfigChangesGet } from 'fleet/hub-api';
import type { ConfigChangePage, ConfigRecordKind } from '../../core/config-history/config-history.domain';
import { toConfigChangePage, toWireRecordKind } from '../config-history.translate';
import { hubConfigChangesKey, lensedKey } from '../../core/query-keys';
import { injectProjectFilter } from '../../core/project-filter';

/** The page size the change log asks for. */
const CHANGES_PAGE = 50;

/**
 * `GET /api/config/changes` — every change to every config record, newest first, a
 * page at a time: each next page asks for the changes `before` the previous page's
 * `next_before`, and a page with none is the last. Under a project lens it sends
 * `?project=`, which keeps that project's changes and the tenant-wide ones beside them
 * (a source, a repository, a secret). The list and the selected entry read the one cache
 * entry the lens (and the optional record-kind filter, sent as `?record_kind=`) keys. Freshness: `hubConfigKey` (`web/projects/hub/src/app/core/query-keys.ts`).
 */
export function injectConfigChangesQuery(kind: () => ConfigRecordKind | null = () => null) {
  const filter = injectProjectFilter();
  return injectInfiniteQuery(() => {
    const project = filter();
    const recordKind = kind();
    return {
      queryKey: [...lensedKey(hubConfigChangesKey, project), { kind: recordKind }],
      initialPageParam: undefined as number | undefined,
      queryFn: async ({ pageParam }: { pageParam: number | undefined }): Promise<ConfigChangesPage> => {
        const { data, error } = await listChangesApiConfigChangesGet({
          query: { before: pageParam, limit: CHANGES_PAGE, ...(project === null ? {} : { project }),
            ...(recordKind === null ? {} : { record_kind: toWireRecordKind(recordKind) }) },
          throwOnError: false,
        });
        if (error) throw error;
        return data ?? { changes: [] };
      },
      getNextPageParam: (last: ConfigChangesPage) => last.next_before ?? undefined,
      select: (data: InfiniteData<ConfigChangesPage, number | undefined>): InfiniteData<ConfigChangePage, number | undefined> => ({
        pages: data.pages.map(toConfigChangePage),
        pageParams: data.pageParams,
      }),
    };
  });
}
