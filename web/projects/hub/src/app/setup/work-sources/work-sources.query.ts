import { injectQuery } from '@tanstack/angular-query-experimental';

import { getWorkSourceApiWorkSourcesSourceGet, listWorkSourcesApiWorkSourcesGet, type WorkSourceSummary } from 'fleet/hub-api';
import { hubConfigListKey, hubConfigRecordKey } from '../../core/query-keys';
import type { WorkSource } from './work-source.domain';
import { fromWorkSourceSummary } from './work-source.translate';

const NOUN = 'work-sources';

/** `GET /api/work-sources` — every work source, retired ones too while
 * `includeRetired()` holds. Freshness: `hubConfigKey` (`web/projects/hub/src/app/core/query-keys.ts`). */
export function injectWorkSourcesQuery(includeRetired: () => boolean) {
  return injectQuery(() => {
    const retired = includeRetired();
    return {
      queryKey: hubConfigListKey(NOUN, retired),
      queryFn: async (): Promise<WorkSourceSummary[]> => {
        const { data, error } = await listWorkSourcesApiWorkSourcesGet({
          query: { include_retired: retired },
          throwOnError: false,
        });
        if (error) throw error;
        return data?.sources ?? [];
      },
      select: (wire: WorkSourceSummary[]): readonly WorkSource[] => wire.map(fromWorkSourceSummary),
    };
  });
}

/** `GET /api/work-sources/{source}` — one work source by its id or slug, at rest while `key()` is `null`. */
export function injectWorkSourceQuery(key: () => string | null) {
  return injectQuery(() => {
    const source = key();
    return {
      queryKey: hubConfigRecordKey(NOUN, source),
      enabled: source !== null,
      queryFn: async (): Promise<WorkSourceSummary> => {
        const { data, error } = await getWorkSourceApiWorkSourcesSourceGet({
          path: { source: source! },
          throwOnError: false,
        });
        if (error) throw error;
        return data!;
      },
      select: (wire: WorkSourceSummary): WorkSource => fromWorkSourceSummary(wire),
    };
  });
}
