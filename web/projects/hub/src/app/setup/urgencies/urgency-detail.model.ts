import type { UrgencyIconDataUrlState } from '../../core/urgency-icon.query';
import type { Urgency } from 'fleet/core';
import type { ViewportMode } from 'fleet/viewport';
import { configActions, type ConfigActionsVm } from '../config-actions.model';
import type { UrgencyDraft } from './urgency.domain';
import type { ConfigRecordVm } from '../config-record-panel';
import type { UrgencyLifecycleVars } from './urgencies.mutations';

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

export function urgencyActions(
  mode: ViewportMode, canEdit: boolean, canControlChunks: boolean, urgency: Urgency | undefined, shown: UrgencyDraft | null,
): ConfigActionsVm | null {
  const actions = configActions(mode, canEdit, urgency);
  if (!actions || !urgency) return null;
  return {
    ...actions, edit: shown !== null,
    retireBlocked: urgency.default ? 'Choose another default before retiring this urgency.' :
      urgency.openChunks > 0 && !canControlChunks ? 'Moving open chunks requires chunk control.' : null,
  };
}

export function urgencyDestinations(records: readonly Urgency[], urgencyId: string | undefined): readonly Urgency[] {
  return records.filter((record) => !record.retired && record.id !== urgencyId);
}

export function urgencyCliCommand(mode: ViewportMode, urgency: Urgency | undefined): string | null {
  return mode === 'mobile' && urgency ? `blizzard hub urgency edit ${urgency.slug}` : null;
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

/** The record a retire confirmation opened on, as the dialog captured it. */
export interface UrgencyRetireSnapshot { readonly key: string; readonly revision: number; readonly openChunks: number }

/** The destination a retire confirmation preselects: the default urgency, else none. */
export function defaultDestination(destinations: readonly Urgency[]): string {
  return destinations.find((u) => u.default)?.id ?? '';
}

/** The captured record a lifecycle change answers to: the retire dialog's while it is open, else none. */
export function retireSnapshot(open: boolean, revision: UrgencyRetireSnapshot | null): UrgencyRetireSnapshot | null {
  return open ? revision : null;
}

/**
 * The lifecycle request for the shown record, or `null` when it must not be sent: the retire dialog opened on
 * another record, or open chunks must move and the chosen destination is not one on offer.
 */
export function urgencyLifecycleVars(
  record: Urgency, snapshot: UrgencyRetireSnapshot | null, retired: boolean, destination: string, destinations: readonly Urgency[],
): UrgencyLifecycleVars | null {
  if (snapshot && snapshot.key !== record.id) return null;
  const moving = retired && (snapshot?.openChunks ?? record.openChunks) > 0;
  if (moving && !destinations.some((u) => u.id === destination)) return null;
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
