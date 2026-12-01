// bzh:frontend-domain-boundary — the hub settings wire read into the settings page's domain.
import { openLookup, openUnknown, readRefusal } from 'fleet/core';
import { type hubApi, type HubSettingRow as WireHubSettingRow, type HubSettingsChange } from 'fleet/hub-api';

import type { HubSettingLifetime, HubSettingSource, HubSettings, HubSettingsDoor, HubSettingsHistoryPage, HubSettingsOperation } from './hub-settings.domain';

const lifetime = openLookup<hubApi.Lifetime, HubSettingLifetime>(
  { pass: 'pass', session: 'session', boot: 'boot', immutable: 'immutable' }, openUnknown,
);
const source = openLookup<WireHubSettingRow['source'], HubSettingSource>({ entry: 'entry', default: 'default' }, openUnknown);
const operation = openLookup<hubApi.Op, HubSettingsOperation>(
  { seed: 'seed', edit: 'edit', create: 'create', retire: 'retire', enable: 'enable' }, openUnknown,
);
const door = openLookup<hubApi.Door, HubSettingsDoor>(
  { seed: 'seed', cli: 'cli', page: 'page', api: 'api', apply: 'apply' }, openUnknown,
);

export function toHubSettings(view: { revision: number; settings: WireHubSettingRow[] }): HubSettings {
  return { revision: view.revision, settings: view.settings.map((row) => ({ ...row, default: row.default, lifetime: lifetime(row.lifetime), source: source(row.source) })) };
}

export function toHubSettingsHistoryPage(page: { changes: HubSettingsChange[]; next_before: number | null }): HubSettingsHistoryPage {
  return {
    next_before: page.next_before,
    changes: page.changes.map((change) => ({ ...change, op: operation(change.op), door: door(change.door), diff: change.diff.map((field) => ({ ...field })) })),
  };
}

/** A whole-page save's outcome: every key written, or none — with the hub's per-key messages and any page-level one. */
export type HubSettingsWriteOutcome =
  | { readonly ok: true }
  | { readonly ok: false; readonly fields: Readonly<Record<string, string>>; readonly form: string | null };

const CONFLICT = 'Someone else changed the settings since this page loaded. Discard to see their values, then reapply yours.';

/** A refused write: a message the hub keys by a key the write sent lands on that key; any other — the whole-config
 * `config` message among them — lands on the page line, worded as any refusal is. */
export function hubSettingsWriteRefusal(error: unknown, keys: readonly string[]): HubSettingsWriteOutcome {
  const problem = typeof error === 'object' && error !== null ? (error as { status?: unknown; type?: unknown; errors?: unknown }) : {};
  if (problem.status === 409 || problem.type === 'urn:blizzard:problem:revision-conflict') return { ok: false, fields: {}, form: CONFLICT };
  const errors = typeof problem.errors === 'object' && problem.errors !== null ? Object.entries(problem.errors) : [];
  const fields: Record<string, string> = {};
  for (const [key, message] of errors) if (keys.includes(key) && typeof message === 'string') fields[key] = message;
  const placed = errors.length > 0 && errors.every(([key]) => key in fields);
  if (placed) return { ok: false, fields, form: null };
  const page = readRefusal(error, { field: () => null, kinds: {} }, 'Save failed.');
  return { ok: false, fields, form: page.ok ? null : (page.form ?? null) };
}
