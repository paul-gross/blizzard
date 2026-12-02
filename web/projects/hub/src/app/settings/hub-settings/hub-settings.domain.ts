// The hub settings domain: the settings read and its revision history. No wire and no Angular.
import type { Open } from 'fleet/core';
import type { ConfigFieldChange } from '../../core/config-history/config-history.domain';

export type HubSettingLifetime = Open<'pass' | 'session' | 'boot' | 'immutable'>;
export type HubSettingSource = Open<'entry' | 'default'>;
export type HubSettingsOperation = Open<'seed' | 'edit' | 'create' | 'retire' | 'enable'>;
export type HubSettingsDoor = Open<'seed' | 'cli' | 'page' | 'api' | 'apply'>;

export interface HubSettingRow {
  readonly key: string;
  readonly value: unknown;
  /** The value the key holds when no entry overrides it; `undefined` when the hub names none. */
  readonly default: unknown;
  readonly lifetime: HubSettingLifetime;
  readonly source: HubSettingSource;
  readonly revision: number | null;
  readonly written_at: string | null;
  readonly written_by: string | null;
}

export interface HubSettings {
  readonly revision: number;
  readonly settings: readonly HubSettingRow[];
}

export interface HubSettingsChange {
  readonly id: number;
  readonly revision: number;
  readonly op: HubSettingsOperation;
  readonly door: HubSettingsDoor;
  readonly actor: string;
  readonly recorded_at: string;
  readonly apply_id: string | null;
  readonly diff: readonly ConfigFieldChange[];
}

export interface HubSettingsHistoryPage {
  readonly changes: readonly HubSettingsChange[];
  readonly next_before: number | null;
}
