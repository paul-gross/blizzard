import { inject } from '@angular/core';
import { injectMutation, QueryClient } from '@tanstack/angular-query-experimental';
import {
  createUrgencyApiUrgenciesPost,
  patchUrgencyApiUrgenciesKeyPatch,
  enableUrgencyApiUrgenciesKeyEnablePost,
  retireUrgencyApiUrgenciesKeyRetirePost,
  positionUrgencyApiUrgenciesOrderPositionPost,
  patchSettingsApiSettingsPatch,
  type UrgencyCreateRequest,
  type UrgencyPatchRequest,
  type UrgencyPositionRequest,
} from 'fleet/hub-api';
import { hubConfigKey } from '../../core/query-keys';

export const urgencyPositionMutationKey = ['hub', 'urgencies', 'position'] as const;
export const urgencyDefaultMutationKey = ['hub', 'urgencies', 'default'] as const;
export const urgencyLifecycleMutationKey = ['hub', 'urgencies', 'lifecycle'] as const;

export function injectCreateUrgencyMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationFn: async (body: UrgencyCreateRequest) => {
      const { data, error } = await createUrgencyApiUrgenciesPost({ body, throwOnError: false });
      if (error) throw error;
      return data!.urgency_id;
    },
    onSettled: () => client.invalidateQueries({ queryKey: hubConfigKey }),
  }));
}
export function injectEditUrgencyMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationFn: async (v: { key: string; revision: number; body: UrgencyPatchRequest }) => {
      const { error } = await patchUrgencyApiUrgenciesKeyPatch({ path: { key: v.key }, headers: { 'if-match': v.revision }, body: v.body, throwOnError: false });
      if (error) throw error;
    },
    onSettled: () => client.invalidateQueries({ queryKey: hubConfigKey }),
  }));
}
/** The lifecycle request for a retire or enable. */
export interface UrgencyLifecycleVars { readonly key: string; readonly revision: number; readonly retired: boolean; readonly moveTo?: string }

export function injectUrgencyLifecycleMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: urgencyLifecycleMutationKey,
    mutationFn: async (v: UrgencyLifecycleVars) => {
      const common = { path: { key: v.key }, headers: { 'if-match': v.revision }, throwOnError: false as const };
      const { error } = v.retired
        ? await retireUrgencyApiUrgenciesKeyRetirePost({ ...common, body: v.moveTo ? { move_to: v.moveTo } : {} })
        : await enableUrgencyApiUrgenciesKeyEnablePost(common);
      if (error) throw error;
    },
    onSettled: () => client.invalidateQueries({ queryKey: hubConfigKey }),
  }));
}
export function injectPositionUrgencyMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: urgencyPositionMutationKey,
    mutationFn: async (body: UrgencyPositionRequest) => {
      const { error } = await positionUrgencyApiUrgenciesOrderPositionPost({ body, throwOnError: false });
      if (error) throw error;
    },
    onSettled: () => client.invalidateQueries({ queryKey: hubConfigKey }),
  }));
}
export function injectDefaultUrgencyMutation() {
  const client = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: urgencyDefaultMutationKey,
    mutationFn: async (v: { key: string; revision: number }) => {
      const { error } = await patchSettingsApiSettingsPatch({ body: { default_urgency: v.key }, headers: { 'if-match': v.revision }, throwOnError: false });
      if (error) throw error;
    },
    onSettled: () => client.invalidateQueries({ queryKey: hubConfigKey }),
  }));
}
