// The hub settings domain: what an edit of one setting holds. No wire and no Angular.
import type { Open } from 'fleet/core';
import type { EditBaseline } from 'fleet/forms';

/** What the edit dialog holds: the value as typed, and whether the key takes its default instead. */
export interface HubSettingDraft {
  value: string;
  useDefault: boolean;
}

/** What an edit of one setting starts from: the key as `id`, the settings revision it was read at, the draft, and the
 * key's value at that same read, which stands in for its type when the typed text is read. */
export interface HubSettingBaseline extends EditBaseline<HubSettingDraft> {
  readonly current: unknown;
}

import type { ConfigFieldChange } from '../config-history.domain';

export type HubSettingLifetime = Open<'pass' | 'session' | 'boot' | 'immutable'>;
export type HubSettingSource = Open<'entry' | 'default'>;
export type HubSettingsOperation = Open<'seed' | 'edit' | 'create' | 'retire' | 'enable'>;
export type HubSettingsDoor = Open<'seed' | 'cli' | 'page' | 'api' | 'apply'>;

export interface HubSettingRow {
  readonly key: string;
  readonly value: unknown;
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
