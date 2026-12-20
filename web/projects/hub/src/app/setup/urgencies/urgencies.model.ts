import type { Urgency } from 'fleet/core';
import type { KitChipOption } from 'fleet/kit/chips';
import { filterByLifecycle, type LifecycleFilter } from '../config-filter.model';
import type { CommandHint } from 'fleet/core';
import { type CommandTarget, hubCommand, placeholder } from '../../core/hub-command.model';
import type { ConfigFieldView } from '../config-field-tree.model';
import { URGENCY_ICON_MAX_BYTES, type UrgencyDraft } from './urgency.domain';
import { URGENCY_COLORS } from './urgency.translate';

/** Keep the hub's live ordering; retired records follow the live set. */
export function visibleUrgencies(records: readonly Urgency[], filter: LifecycleFilter): readonly Urgency[] {
  return filterByLifecycle(records, filter);
}

import type { UrgencyMove } from './urgency.domain';
import { movedItem } from '../../core/array-move';
import { urgencyOptions as buildUrgencyOptions } from '../../core/urgency-options.model';

export function urgencyPosition(rows: readonly Urgency[], from: number, to: number): UrgencyMove | null {
  if (from === to || from < 0 || to < 0 || from >= rows.length || to >= rows.length) return null;
  const ordered = movedItem(rows, from, to);
  return { urgency: ordered[to].id, after: to === 0 ? null : ordered[to - 1].id };
}

export function overlayUrgencies(records: readonly Urgency[], moves: readonly UrgencyMove[], defaults: readonly { key: string }[]): readonly Urgency[] {
  let rows = [...records];
  for (const move of moves) {
    const item = rows.find((row) => row.id === move.urgency);
    if (!item || (move.after && !rows.some((row) => row.id === move.after))) continue;
    rows = rows.filter((row) => row.id !== move.urgency);
    const index = move.after ? rows.findIndex((row) => row.id === move.after) + 1 : 0;
    rows.splice(index, 0, item);
  }
  const selected = defaults.at(-1)?.key;
  return selected ? rows.map((row) => ({ ...row, default: row.id === selected })) : rows;
}

export function urgencyOptions(records: readonly Urgency[]): readonly KitChipOption[] {
  return buildUrgencyOptions(records, { key: 'id', retired: 'include' });
}

/** The commands a phone shows beside the list for the writes it cannot make there. */
export function urgencyListCliHints(target: CommandTarget): readonly CommandHint[] {
  const slug = placeholder('slug');
  return [
    hubCommand('Create:', ['urgency', 'create', slug], target),
    hubCommand('Set default:', ['settings', 'set', 'default_urgency', slug], target),
    hubCommand('Move first:', ['urgency', 'position', slug, '--first'], target),
  ];
}

/** The urgency fields as the create and edit surfaces show them. */
export const URGENCY_FIELDS: readonly ConfigFieldView<UrgencyDraft>[] = [
  { key: 'slug', label: 'Slug', kind: 'text', createOnly: true },
  { key: 'name', label: 'Name', kind: 'text' },
  { key: 'color', label: 'Color', kind: 'color', options: URGENCY_COLORS.map((value) => ({ value, label: value })) },
  { key: 'mark', label: 'Mark', kind: 'mark', maxImageBytes: URGENCY_ICON_MAX_BYTES, markImageSource: 'data' },
];
