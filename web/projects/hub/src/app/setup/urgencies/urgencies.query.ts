import { injectQuery } from '@tanstack/angular-query-experimental';
import {
  getUrgencyApiUrgenciesKeyGet,
  type UrgencyView,
  getSettingsApiSettingsGet,
  type SettingsView,
} from 'fleet/hub-api';
import { hubConfigRecordKey, hubTenantSettingsKey } from '../../core/query-keys';
import { URGENCIES_POLL_MS } from '../../core/urgencies.query';
import { fromSettingsView } from './urgency.translate';
import { fromUrgencyView } from '../../core/urgency.translate';

function urgencyQueryOptions(value: string | null) {
  return {
      queryKey: hubConfigRecordKey('urgencies', value), enabled: value !== null,
      refetchInterval: URGENCIES_POLL_MS, refetchOnWindowFocus: true, refetchOnReconnect: true,
      queryFn: async (): Promise<UrgencyView> => {
        const { data, error } = await getUrgencyApiUrgenciesKeyGet({ path: { key: value! }, throwOnError: false });
        if (error) throw error;
        return data!;
      },
  };
}

export function domainUrgencyQueryOptions(value: string | null) {
  return { ...urgencyQueryOptions(value), select: fromUrgencyView };
}

export function injectDomainUrgencyQuery(key: () => string | null) {
  return injectQuery(() => domainUrgencyQueryOptions(key()));
}


export function injectSettingsQuery() {
  return injectQuery(() => ({
    queryKey: hubTenantSettingsKey,
    select: fromSettingsView,
    refetchInterval: URGENCIES_POLL_MS, refetchOnWindowFocus: true, refetchOnReconnect: true,
    queryFn: async (): Promise<SettingsView> => {
      const { data, error } = await getSettingsApiSettingsGet({ throwOnError: false });
      if (error) throw error;
      return data!;
    },
  }));
}
