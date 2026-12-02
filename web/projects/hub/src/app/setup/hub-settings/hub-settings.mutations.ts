import { inject } from '@angular/core';
import { injectMutation, QueryClient } from '@tanstack/angular-query-experimental';
import { patchSettingsApiAdminSettingsPatch } from 'fleet/hub-api';
import { hubSettingsHistoryKey, hubSettingsKey } from '../../core/query-keys';

/** Writes every changed key in one atomic PATCH against `revision`: the hub applies all of it or none. */
export function injectHubSettingsWriteMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationFn: async (v: { revision: number; set: Record<string, unknown>; unset: string[] }) => {
      const { error } = await patchSettingsApiAdminSettingsPatch({ headers: { 'if-match': v.revision }, body: { set: v.set, unset: v.unset } });
      if (error) throw error;
    },
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: hubSettingsKey }), client.invalidateQueries({ queryKey: hubSettingsHistoryKey })]).then(() => undefined),
  }));
}
