import type { UrgencyIconDataUrlState } from '../../core/urgency-icon.query';
import { type CommandHint, openWord, type Urgency } from 'fleet/core';
import type { ViewportMode } from 'fleet/viewport';
import { configActions, type ConfigActionsVm } from '../config-actions.model';
import type { UrgencyDraft } from './urgency.domain';
import type { ConfigRecordVm } from '../config-record-panel';
import type { UrgencyLifecycleVars } from './urgencies.mutations';
import { type CommandTarget, hubCommand, placeholder } from '../../core/hub-command.model';
import { activeDefaultUrgency } from '../../core/urgency-default.domain';

export function urgencyRecordVm(urgency: Urgency | undefined): ConfigRecordVm | null {
  if (!urgency) return null;
  return {
    name: urgency.name, badges: [], revision: urgency.revision,
    facts: [
      { label: 'Slug', value: urgency.slug }, { label: 'Color', value: urgency.color },
      { label: 'Open chunks', value: String(urgency.openChunks) }, { label: 'Default', value: urgency.default ? 'Yes' : 'No' },
    ],
    note: urgency.retired ? 'Retired' : null, links: null, hasHistory: true,
  };
}

/** Why Retire is withheld, from the hub's refusal; `null` when a retire may proceed, naming a destination if it must. */
export function retireBlockedReason(refusal: Urgency['retireRefusal']): string | null {
  switch (refusal) {
    case null:
    case 'in_use':
      return null;
    case 'is_default':
      return 'Choose another default before retiring this urgency.';
    case 'move_refused':
      return 'Moving open chunks requires chunk control.';
    default:
      return `Refused (${openWord(refusal)})`;
  }
}

export function urgencyActions(mode: ViewportMode, canEdit: boolean, urgency: Urgency | undefined, shown: UrgencyDraft | null): ConfigActionsVm | null {
  const actions = configActions(mode, canEdit, urgency);
  if (!actions || !urgency) return null;
  return { ...actions, edit: shown !== null, retireBlocked: retireBlockedReason(urgency.retireRefusal) };
}

export function urgencyDestinations(records: readonly Urgency[], urgencyId: string | undefined): readonly Urgency[] {
  return records.filter((record) => !record.retired && record.id !== urgencyId);
}

/**
 * The commands a phone shows for the shown urgency's actions, or `null` off a phone or with no record. Retire names a
 * destination when the hub refuses a retire that names none for open chunks.
 */
export function urgencyCliCommand(
  mode: ViewportMode, urgency: Urgency | undefined, target: CommandTarget,
): readonly CommandHint[] | null {
  if (mode !== 'mobile' || !urgency) return null;
  const { slug } = urgency;
  const edit = hubCommand('Edit:', ['urgency', 'edit', slug, '--name', placeholder('name')], target);
  if (urgency.retired) return [edit, hubCommand('Enable:', ['urgency', 'enable', slug], target)];
  const moving = urgency.retireRefusal === 'in_use' || urgency.retireRefusal === 'move_refused';
  return [
    edit,
    hubCommand('Retire:', ['urgency', 'retire', slug, ...(moving ? ['--move-to', placeholder('slug')] : [])], target),
    hubCommand('Set default:', ['settings', 'set', 'default_urgency', slug], target),
    hubCommand('Move first:', ['urgency', 'position', slug, '--first'], target),
  ];
}

/** A draft may use only a completed conversion of the currently addressed icon. */
export function urgencyImageUrl(state: UrgencyIconDataUrlState): string | null {
  return state.status === 'success' ? state.url : null;
}

/** Explain why image-backed editing is unavailable rather than presenting an empty mark. */
export function urgencyImageError(urgency: Urgency | undefined, actions: ConfigActionsVm | null, state: UrgencyIconDataUrlState): string | null {
  return urgency?.icon && actions && state.status === 'error'
    ? 'Could not load the urgency image. A new edit is unavailable.' : null;
}

/** The record a retire confirmation opened on, as the dialog captured it, and whether the hub asks for a destination. */
export interface UrgencyRetireSnapshot {
  readonly key: string; readonly revision: number; readonly openChunks: number; readonly needsDestination: boolean;
}

/** The snapshot a retire confirmation captures from the record it opens on. */
export function toRetireSnapshot(record: Urgency): UrgencyRetireSnapshot {
  return { key: record.id, revision: record.revision, openChunks: record.openChunks, needsDestination: record.retireRefusal === 'in_use' };
}

/** The destination a retire confirmation preselects: the default urgency, else none. */
export function defaultDestination(destinations: readonly Urgency[]): string {
  return activeDefaultUrgency(destinations)?.id ?? '';
}

/** The retire dialog's snapshot while it names the shown record, else none — the route can move to another record
 * while a dialog is open. */
export function retireSnapshot(snapshot: UrgencyRetireSnapshot | null, recordId: string | null): UrgencyRetireSnapshot | null {
  return snapshot !== null && snapshot.key === recordId ? snapshot : null;
}

/**
 * The lifecycle request for the shown record, or `null` when it must not be sent: the retire dialog opened on
 * another record, or the hub asked for a destination and none is chosen. The hub judges the destination itself.
 */
export function urgencyLifecycleVars(
  record: Urgency, snapshot: UrgencyRetireSnapshot | null, retired: boolean, destination: string,
): UrgencyLifecycleVars | null {
  if (snapshot && snapshot.key !== record.id) return null;
  const moving = retired && !!snapshot?.needsDestination;
  if (moving && !destination) return null;
  return { key: record.id, revision: snapshot?.revision ?? record.revision, retired, ...(moving ? { moveTo: destination } : {}) };
}

/** The default urgency's id: the newest in-flight default change, else the settings' default. */
export function effectiveDefaultId(pending: readonly { readonly key: string }[], settingsDefault: string | null | undefined): string | null {
  return pending.at(-1)?.key ?? settingsDefault ?? null;
}

/** Whether "Make default" shows: an editor off mobile, on a live urgency that is not already the default. */
export function canMakeDefault(mode: ViewportMode, canEdit: boolean, urgency: Urgency | undefined, defaultId: string | null): boolean {
  return mode !== 'mobile' && canEdit && !!urgency && !urgency.retired && defaultId !== urgency.id;
}
