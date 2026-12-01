import { computed } from '@angular/core';

import { injectHubSettingsWriteMutation } from './hub-settings.mutations';
import { hubSettingsWriteRefusal, type HubSettingsWriteOutcome } from './hub-settings.translate';

/** Saves the page's changed keys in one write. Resolves once the settings read has refreshed. */
export function injectHubSettingsWriter() {
  const mutation = injectHubSettingsWriteMutation();
  return {
    pending: computed(() => mutation.isPending()),
    async write(save: { revision: number; set: Record<string, unknown>; unset: string[] }): Promise<HubSettingsWriteOutcome> {
      try {
        await mutation.mutateAsync(save);
        return { ok: true };
      } catch (error) {
        return hubSettingsWriteRefusal(error, [...Object.keys(save.set), ...save.unset]);
      }
    },
  };
}
