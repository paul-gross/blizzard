import { openWord } from 'fleet/core';
import type { HubSettingsChange } from './hub-settings.domain';
import type { ChangeEntryVm } from '../changes/changes.model';

/** One change-entry panel per settings revision, each holding its single change. */
export function changeEntriesOf(changes: readonly HubSettingsChange[]): readonly ChangeEntryVm[] {
  return changes.map((c) => ({
    title: `Revision ${c.revision} · ${openWord(c.op)}`,
    actor: c.actor,
    door: openWord(c.door),
    at: c.recorded_at,
    rows: [{ id: c.id, title: 'hub settings', route: null, diff: c.diff, revisionStep: null }],
  }));
}

export function changesOf(pages: readonly { changes: readonly HubSettingsChange[] }[] | undefined): HubSettingsChange[] {
  return pages?.flatMap((page) => page.changes) ?? [];
}
export function revisionsOf(changes: readonly HubSettingsChange[]) {
  return changes.map((c) => ({ id: c.id, revision: c.revision, op: openWord(c.op), fields: '', at: c.recorded_at, actor: c.actor, door: openWord(c.door) }));
}
