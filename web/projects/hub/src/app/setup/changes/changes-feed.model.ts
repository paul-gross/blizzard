import { localDay, openLookup } from 'fleet/core';
import { type Tone, toneColor } from 'fleet/kit';
import { type KitChipOption } from 'fleet/kit/chips';

import type { RecordCardCatalogues } from '../cards/record-cards.model';
import type { ConfigChange, ConfigRecordKind } from '../../core/config-history/config-history.domain';
import { changeActor } from '../../core/config-history/config-history.model';
import { formatDiffValue } from '../../core/config-history/config-field-diff.model';
import { recordKindLabel, recordRoute } from '../config-links.model';

/** The glyph a change's op shows — the op's own, or a neutral dot for an op this build does not know. */
export type ChangeIcon = 'create' | 'edit' | 'retire' | 'other';

/** How a change's op reads: its glyph and the tone that colours it. */
export interface ChangeOpLook {
  readonly icon: ChangeIcon;
  readonly tone: Tone;
}

/** The hub's change ops — every op a change log row may carry. */
type ChangeOp = 'create' | 'edit' | 'retire' | 'enable' | 'replace';

/** Each change op's look; an op a newer hub sends reads neutral. */
export const changeOpLook = openLookup<ChangeOp, ChangeOpLook>({
  create: { icon: 'create', tone: 'done' },
  enable: { icon: 'create', tone: 'done' },
  edit: { icon: 'edit', tone: 'spawning' },
  replace: { icon: 'edit', tone: 'spawning' },
  retire: { icon: 'retire', tone: 'stale' },
}, () => ({ icon: 'other', tone: 'idle' }));

export interface FeedFieldVm {
  readonly field: string;
  readonly old: string;
  readonly new: string;
}

/** One change as a feed card. */
export interface FeedChangeVm {
  readonly id: number;
  readonly kind: string;
  readonly kindLabel: string;
  /** The record's display name, or `null` for a change that reads as a sentence instead. */
  readonly name: string | null;
  readonly route: readonly string[] | null;
  readonly op: string;
  /** A whole-line headline for a record with no name of its own (urgency order, settings). */
  readonly sentence: string | null;
  readonly icon: ChangeIcon;
  /** The op's tone colour. */
  readonly color: string;
  readonly actor: string;
  readonly actorId: string;
  readonly door: string;
  readonly applyId: string | null;
  readonly at: string;
  readonly created: boolean;
  readonly fields: readonly FeedFieldVm[];
  /** A change with no field diff (a secret's value replace) — the revision step it made. */
  readonly note: string | null;
  /** The keys a deep link may name this card by. */
  readonly keys: readonly string[];
}

export interface FeedDayVm {
  readonly day: string;
  readonly label: string;
  readonly changes: readonly FeedChangeVm[];
}

const SENTENCE: Readonly<Record<string, string>> = {
  urgency_order: 'urgency order changed',
  tenant_settings: 'tenant settings changed',
};

export function feedChange(change: ConfigChange, names: ReadonlyMap<string, string>): FeedChangeVm {
  const look = changeOpLook(change.op);
  const sentence = SENTENCE[change.record_kind] ?? null;
  const name = sentence ? null : (change.record_label ?? names.get(change.record_key) ?? change.record_key);
  return {
    id: change.id,
    kind: change.record_kind,
    kindLabel: recordKindLabel(change.record_kind),
    name,
    route: sentence ? null : recordRoute(change.record_kind, change.record_key),
    op: change.op,
    sentence,
    icon: look.icon,
    color: toneColor(look.tone),
    actor: changeActor(change),
    actorId: change.actor,
    door: change.door,
    applyId: change.apply_id,
    at: change.recorded_at,
    created: change.op === 'create',
    fields: change.diff.map((d) => ({
      field: d.field,
      old: formatDiffValue(d.old_label ?? names.get(String(d.old)) ?? d.old),
      new: formatDiffValue(d.new_label ?? names.get(String(d.new)) ?? d.new),
    })),
    note: change.op === 'replace' && change.diff.length === 0 ? `value r${change.revision - 1} → r${change.revision}` : null,
    keys: [String(change.id), ...(change.apply_id ? [`apply-${change.apply_id}`] : [])],
  };
}

/** Groups newest-first changes by local day, each headed by its day label against `now`. */
export function feedDays(changes: readonly FeedChangeVm[], now: Date): readonly FeedDayVm[] {
  const days: { day: string; label: string; changes: FeedChangeVm[] }[] = [];
  for (const change of changes) {
    const day = localDay(change.at, now) ?? { key: '', label: '' };
    const last = days.at(-1);
    if (last?.day === day.key) last.changes.push(change);
    else days.push({ day: day.key, label: day.label, changes: [change] });
  }
  return days;
}

export interface FeedFilter {
  readonly actor: string;
  readonly door: string;
  readonly op: string;
}

export function filterFeed(changes: readonly FeedChangeVm[], f: FeedFilter): readonly FeedChangeVm[] {
  return changes.filter((c) =>
    (!f.actor || c.actorId === f.actor) && (!f.door || c.door === f.door) && (!f.op || c.op === f.op));
}

/** Record ids → display names, for keys and diff values the hub sent without a label. */
export function recordNames(
  urgencies: readonly { readonly id: string; readonly name: string }[], catalogues: RecordCardCatalogues,
): ReadonlyMap<string, string> {
  const map = new Map<string, string>();
  const add = (id: string | null | undefined, name: string | null | undefined) => { if (id && name) map.set(id, name); };
  for (const u of urgencies) add(u.id, u.name);
  for (const r of [...catalogues.repositories ?? [], ...catalogues.workSources ?? [], ...catalogues.forges ?? [], ...catalogues.credentials ?? []]) {
    add(r.id, r.slug || r.name);
  }
  return map;
}

/** The loaded changes as feed cards. */
export function feedChanges(changes: readonly ConfigChange[], names: ReadonlyMap<string, string>): readonly FeedChangeVm[] {
  return changes.map((change) => feedChange(change, names));
}

/** Every record kind the log can name — the Kind filter's fixed option set. */
const RECORD_KINDS: readonly ConfigRecordKind[] = [
  'project', 'project_repository_link', 'project_source_link', 'repository', 'work_source', 'forge', 'credential',
  'secret', 'scope', 'routine', 'cadence', 'urgency', 'urgency_order', 'tenant_settings',
];

/** The Kind filter's options — every record kind, by label, after the "Kind" catch-all. */
export const KIND_OPTIONS: readonly KitChipOption[] = [
  { value: '', label: 'Kind', testid: 'changes-kind-all' },
  ...[...RECORD_KINDS].sort((a, b) => recordKindLabel(a).localeCompare(recordKindLabel(b)))
    .map((k) => ({ value: k, label: recordKindLabel(k), testid: `changes-kind-${k}` })),
];

export interface FeedFilterOptions {
  readonly actor: readonly KitChipOption[];
  readonly door: readonly KitChipOption[];
  readonly op: readonly KitChipOption[];
}

function optionsOf(
  changes: readonly FeedChangeVm[], label: string, testid: string, selected: string,
  valueOf: (c: FeedChangeVm) => readonly [string, string],
): readonly KitChipOption[] {
  const seen = new Map<string, string>();
  for (const c of changes) {
    const [value, text] = valueOf(c);
    if (!seen.has(value)) seen.set(value, text);
  }
  if (selected && !seen.has(selected)) seen.set(selected, selected);
  return [
    { value: '', label, testid: `${testid}-all` },
    ...[...seen].sort((a, b) => a[1].localeCompare(b[1])).map(([value, text]) => ({ value, label: text, testid: `${testid}-${value}` })),
  ];
}

/** The Actor, Door, and Operation filters' options — the values the loaded changes carry, by label. A chosen
 * value the loaded changes no longer carry (Kind re-read the log) stays offered, by its raw value, so the select
 * never holds a value it cannot show and the filter keeps searching as older pages load. */
export function feedFilterOptions(changes: readonly FeedChangeVm[], selected: FeedFilter): FeedFilterOptions {
  return {
    actor: optionsOf(changes, 'Actor', 'changes-actor', selected.actor, (c) => [c.actorId, c.actor]),
    door: optionsOf(changes, 'Door', 'changes-door', selected.door, (c) => [c.door, c.door]),
    op: optionsOf(changes, 'Operation', 'changes-op', selected.op, (c) => [c.op, c.op]),
  };
}

/** The feed's empty copy: nothing recorded (of the chosen kind), or nothing loaded matches the filters. */
export function feedEmptyText(loaded: number, kind: string): string {
  if (loaded > 0) return 'No changes match these filters.';
  return kind ? 'No changes of this kind recorded.' : 'No configuration changes recorded.';
}

/** Fields a card shows before folding the rest behind "+N more". */
export const FOLD_AT = 4;

/** The fields a card shows — all of them once expanded or when few, else the first few above the "+N more" line. */
export function visibleFields(fields: readonly FeedFieldVm[], expanded: boolean): readonly FeedFieldVm[] {
  return fields.length > FOLD_AT && !expanded ? fields.slice(0, FOLD_AT - 1) : fields;
}

/** Whether a card folds fields away behind "+N more". */
export function foldsFields(fields: readonly FeedFieldVm[], expanded: boolean): boolean {
  return fields.length > FOLD_AT && !expanded;
}

/** How many older pages a deep link may pull in looking for its change. */
export const DEEP_LINK_PAGES = 10;

export interface DeepLinkState {
  /** The change key the route names, or `null` without a deep link. */
  readonly key: string | null;
  /** The key already scrolled to. */
  readonly scrolledTo: string | null;
  readonly changes: readonly FeedChangeVm[];
  readonly pending: boolean;
  readonly fetching: boolean;
  readonly pages: number;
  readonly hasMore: boolean;
}

/** What a deep link does next: nothing, scroll to its loaded card, page back for it, or give up. */
export type DeepLinkStep = 'idle' | 'wait' | 'scroll' | 'load' | 'missing';

export function deepLinkStep(s: DeepLinkState): DeepLinkStep {
  if (s.key === null || s.key === s.scrolledTo) return 'idle';
  if (s.pending) return 'wait';
  const key = s.key;
  if (s.changes.some((c) => c.keys.includes(key))) return 'scroll';
  if (s.hasMore && s.pages < DEEP_LINK_PAGES) return 'load';
  return s.fetching ? 'wait' : 'missing';
}

/** The feed's chosen filter values — Kind on the hub, the rest over the loaded changes; `''` is "any". */
export interface FeedSelection {
  readonly kind: string;
  readonly actor: string;
  readonly door: string;
  readonly op: string;
}

/** One filter's new value. */
export interface FeedFilterChoice {
  readonly field: keyof FeedSelection;
  readonly value: string;
}

/** Whether the selection narrows only the loaded changes — Actor, Door, or Operation is set. */
export function narrowsLoaded(s: FeedSelection): boolean {
  return !!(s.actor || s.door || s.op);
}
