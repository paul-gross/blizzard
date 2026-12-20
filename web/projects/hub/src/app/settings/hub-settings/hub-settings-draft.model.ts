// The settings page's working copy: one draft per key the operator touched, read against the key's catalog entry.
import { formatAbsolute, settingValueText } from 'fleet/core';

import { fallbackSpec, HUB_SETTING_GROUPS, settingSpec, type SettingSpec, type SettingUnit } from './hub-settings-catalog.model';
import type { HubSettingRow } from './hub-settings.domain';
import { type CommandTarget, hubCommand, placeholder, UNKNOWN_TARGET } from '../../core/hub-command.model';

/** What the operator holds for one key: the control's text, the unit it is typed in, and whether the key goes back
 * to its default on save. A boolean is `'true'`/`'false'`, a set is its members joined by `,`. */
export interface SettingDraft {
  readonly text: string;
  readonly unit: number;
  readonly reset: boolean;
  /** The exact number `text` shows after a unit switch; the text alone may not read back to it. Typing drops it. */
  readonly exact?: number;
}

export type ParsedDraft = { readonly value: unknown } | { readonly error: string };

/** The largest unit that holds `value` whole, else the smallest. */
export function unitFor(units: readonly SettingUnit[] | undefined, value: unknown): number {
  if (!units?.length || typeof value !== 'number') return 1;
  const whole = [...units].reverse().find((u) => value !== 0 && value % u.factor === 0);
  return (whole ?? units[0]).factor;
}

function outsideBoardPrecision(spec: SettingSpec, value: unknown): boolean {
  return spec.kind.type === 'number' && spec.kind.integer && typeof value === 'number' && !Number.isSafeInteger(value);
}

export function textOf(spec: SettingSpec, value: unknown, unit: number): string {
  const kind = spec.kind;
  if (kind.type === 'set') return Array.isArray(value) ? value.join(',') : '';
  if (kind.type === 'number' && typeof value === 'number') {
    if (outsideBoardPrecision(spec, value)) return '';
    return String(value / unit);
  }
  return value === undefined ? '' : settingValueText(value);
}

/** The draft a key opens at: its value as text, in `unit` when the operator picked one, else its natural unit. */
export function draftOf(spec: SettingSpec, value: unknown, unit?: number): SettingDraft {
  if (spec.kind.type !== 'number') return { text: textOf(spec, value, 1), unit: 1, reset: false };
  unit ??= unitFor(spec.kind.units, value);
  // A unit-only change leaves no edited draft. Rebuild from the saved number, not its rounded display text.
  const draft = { text: textOf(spec, value, unit), unit, reset: false };
  return typeof value === 'number' && Number.isFinite(value) && !outsideBoardPrecision(spec, value)
    ? { ...draft, exact: value }
    : draft;
}

/** Scale decimal digits before converting to a JS number: even a safe whole product can be off by one
 * if the decimal was rounded to a float first. Bound powers of ten before evaluating typed exponents. */
function wholeUnits(text: string, unit: number, base: string): number | { error: string } {
  const match = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(text);
  if (!match || (!match[2] && !match[3])) return { error: 'Enter a number.' };
  const [, sign, whole, fraction = '', exponent = '0'] = match;
  const digits = whole + fraction;
  const product = BigInt(digits) * BigInt(unit);
  if (product === 0n) return 0;
  const scale = fraction.length - Number(exponent);
  if (scale < -15) return Infinity;
  const fractional = { error: `Must be a whole number of ${base}.` };
  if (scale > digits.length + String(unit).length) return fractional;
  const divisor = 10n ** BigInt(Math.max(scale, 0));
  if (product % divisor !== 0n) return fractional;
  const magnitude = (product / divisor) * 10n ** BigInt(Math.max(-scale, 0));
  return Number(sign === '-' ? -magnitude : magnitude);
}

/** How to set a value the board cannot hold exactly. */
function tooLarge(key: string, target: CommandTarget): string {
  const hint = hubCommand('', ['admin', 'settings', 'set', key, placeholder('value')], target, { hubWide: true });
  return ['Too large for the board. Set the exact value with:', hint.command, ...hint.needs].join(' ');
}

/** The value a draft sends, or why it cannot be sent. */
export function parseDraft(spec: SettingSpec, draft: SettingDraft, current: unknown, target: CommandTarget = UNKNOWN_TARGET): ParsedDraft {
  const kind = spec.kind;
  const text = draft.text.trim();
  switch (kind.type) {
    case 'bool':
      return { value: text === 'true' };
    case 'enum':
      return kind.choices.some((c) => c.value === text) ? { value: text } : { error: 'Choose one of the options.' };
    case 'set': {
      const picked = text ? text.split(',') : [];
      if (picked.length === 0) return { error: 'Choose at least one.' };
      return { value: kind.choices.map((c) => c.value).filter((v) => picked.includes(v)) };
    }
    case 'number': {
      const exact = draft.exact !== undefined && draft.text === textOf(spec, draft.exact, draft.unit) ? draft.exact : undefined;
      const product = exact ?? (kind.integer && text ? wholeUnits(text, draft.unit, kind.base) : Number(text) * draft.unit);
      if (typeof product !== 'number') return product;
      if ((kind.integer && Math.abs(product) > Number.MAX_SAFE_INTEGER) || (text === '' && outsideBoardPrecision(spec, current))) {
        return { error: tooLarge(spec.key, target) };
      }
      if (exact !== undefined) return { value: exact };
      if (text === '' || !Number.isFinite(product)) return { error: 'Enter a number.' };
      const raw = Number.isInteger(product) ? product : Number(product.toPrecision(15));
      if (raw < kind.min) {
        if (kind.min === Number.MIN_VALUE) return { error: 'Must be more than 0.' };
        return { error: kind.min <= 0 ? 'Must be 0 or more.' : `Must be at least ${kind.min} ${kind.base}.` };
      }
      if (kind.max !== undefined && raw > kind.max) return { error: `Must be at most ${kind.max}.` };
      return { value: raw };
    }
    case 'json': {
      if (typeof current === 'string') return { value: draft.text };
      try {
        return { value: JSON.parse(draft.text) as unknown };
      } catch {
        return { error: 'Enter a valid JSON value.' };
      }
    }
    default:
      return { error: 'This setting cannot be edited here.' };
  }
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** One key as the page lays it out: its catalog entry, its value on the hub, and the operator's draft over it. */
export interface SettingFieldVm {
  readonly spec: SettingSpec;
  readonly row: HubSettingRow;
  readonly draft: SettingDraft;
  readonly parsed: ParsedDraft;
  /** Whether saving would write anything for this key. */
  readonly dirty: boolean;
  /** Whether the hub holds an entry for it, so it can go back to its default. */
  readonly overridden: boolean;
  readonly defaultText: string | null;
  /** Whether the hub's saved value equals the key's default. */
  readonly matchesDefault: boolean;
  /** When the key's entry was last written, for people; empty when the hub names no time. */
  readonly writtenAt: string;
  /** The raw value the typed text stands for, when it is typed in a unit other than the key's base. */
  readonly rawHint: string | null;
}

export interface SettingGroupVm {
  readonly id: string;
  readonly title: string;
  readonly intro: string;
  readonly fields: readonly SettingFieldVm[];
}

/** The key's default as the source line words it; `null` when the hub names none. */
export function defaultText(spec: SettingSpec, value: unknown): string | null {
  const kind = spec.kind;
  if (value === undefined) return null;
  if (kind.type === 'bool') return value ? 'on' : 'off';
  if (kind.type === 'enum') return kind.choices.find((c) => c.value === value)?.label ?? String(value);
  if (kind.type === 'set' && Array.isArray(value)) return kind.choices.filter((c) => value.includes(c.value)).map((c) => c.label).join(', ');
  if (kind.type === 'number' && typeof value === 'number') {
    const unit = unitFor(kind.units, value);
    const label = kind.units?.find((u) => u.factor === unit)?.label ?? kind.base;
    return `${textOf(spec, value, unit)} ${label}`;
  }
  return settingValueText(value);
}

/** The spec with any choice the hub holds but the catalog does not name added as itself, so it shows and is kept. */
export function openSpec(spec: SettingSpec, value: unknown): SettingSpec {
  const kind = spec.kind;
  if (kind.type !== 'enum' && kind.type !== 'set') return spec;
  const held = kind.type === 'enum' ? [value] : Array.isArray(value) ? value : [];
  const known = new Set(kind.choices.map((c) => c.value));
  const extra = held.filter((v): v is string => typeof v === 'string' && !known.has(v));
  if (extra.length === 0) return spec;
  const choices = [...kind.choices, ...extra.map((v) => ({ value: v, label: v, description: 'A value this page does not describe.' }))];
  return { ...spec, kind: { ...kind, choices } };
}

function fieldOf(catalogSpec: SettingSpec, row: HubSettingRow, edited: SettingDraft | undefined, unit: number | undefined, target?: CommandTarget): SettingFieldVm {
  const spec = openSpec(catalogSpec, row.value);
  const draft = edited ?? draftOf(spec, row.value, unit);
  const overridden = row.source === 'entry';
  const parsed = parseDraft(spec, draft, row.value, target);
  const kind = spec.kind;
  // Switching units on a saved integer outside board precision keeps its blank display and CLI guidance.
  // Only a replacement or an explicit reset should put that key in the write.
  const unchangedBlank = draft.text === '' && outsideBoardPrecision(spec, row.value);
  const dirty = edited !== undefined && (draft.reset ? overridden : !unchangedBlank && ('error' in parsed || !same(parsed.value, row.value)));
  const rawHint =
    kind.type === 'number' && draft.unit !== 1 && 'value' in parsed ? `= ${(parsed.value as number).toLocaleString()} ${kind.base}` : null;
  const matchesDefault = row.default !== undefined && same(row.value, row.default);
  return { spec, row, draft, parsed, dirty, overridden, defaultText: defaultText(spec, row.default), matchesDefault, rawHint,
    writtenAt: formatAbsolute(row.written_at) };
}

/** The catalog's groups over the hub's rows, with any key the catalog does not know under "Other". A catalog key the
 * hub does not serve is left out. */
export function groupsOf(
  rows: readonly HubSettingRow[],
  drafts: Readonly<Record<string, SettingDraft>>,
  units: Readonly<Record<string, number>> = {},
  target?: CommandTarget,
): readonly SettingGroupVm[] {
  const byKey = new Map(rows.map((r) => [r.key, r]));
  const groups: SettingGroupVm[] = HUB_SETTING_GROUPS.map((g) => ({
    id: g.id,
    title: g.title,
    intro: g.intro,
    fields: g.settings.flatMap((spec) => {
      const row = byKey.get(spec.key);
      return row ? [fieldOf(spec, row, drafts[spec.key], units[spec.key], target)] : [];
    }),
  }));
  const other = rows.filter((r) => !settingSpec(r.key)).map((r) => fieldOf(fallbackSpec(r.key), r, drafts[r.key], units[r.key], target));
  if (other.length) groups.push({ id: 'other', title: 'Other', intro: 'Settings this page does not describe yet, edited as raw JSON values.', fields: other });
  return groups.filter((g) => g.fields.length > 0);
}

/** The write a save sends: each dirty key set to its parsed value or unset; `null` while any dirty key fails to parse. */
export function writeOf(fields: readonly SettingFieldVm[]): { set: Record<string, unknown>; unset: string[] } | null {
  const set: Record<string, unknown> = {};
  const unset: string[] = [];
  for (const f of fields) {
    if (!f.dirty) continue;
    if (f.draft.reset) unset.push(f.spec.key);
    else if ('error' in f.parsed) return null;
    else set[f.spec.key] = f.parsed.value;
  }
  return { set, unset };
}

/** Whether any key holds a change the hub has not saved. */
export function hasUnsaved(groups: readonly SettingGroupVm[]): boolean {
  return groups.some((g) => g.fields.some((f) => f.dirty));
}

/** What a save sends — the revision the page read and every changed key — or `null` when there is nothing to send,
 * a changed key does not parse, or the settings have not been read. */
export function saveOf(
  revision: number | undefined,
  groups: readonly SettingGroupVm[],
): { revision: number; set: Record<string, unknown>; unset: string[] } | null {
  const write = writeOf(groups.flatMap((g) => g.fields));
  if (revision === undefined || write === null || !hasUnsaved(groups)) return null;
  return { revision, ...write };
}

/** The per-key errors without `key`'s. */
export function withoutError(errors: Readonly<Record<string, string>>, key: string): Readonly<Record<string, string>> {
  return Object.fromEntries(Object.entries(errors).filter(([k]) => k !== key));
}

/** A key's status chip: whether it holds an unsaved change, a custom value, or the default. */
export interface SettingStatus {
  readonly tone: 'unsaved' | 'custom' | 'default';
  readonly text: string;
}

export function statusOf(field: SettingFieldVm): SettingStatus {
  if (field.dirty) return { tone: 'unsaved', text: field.draft.reset ? 'Unsaved · back to default' : 'Unsaved' };
  if (field.overridden) return { tone: 'custom', text: field.matchesDefault ? 'Custom · same as default' : 'Custom' };
  return { tone: 'default', text: 'Default' };
}

/** The settings read a draft is measured against: the one captured when editing began, else the live one. */
export function editBaseOf<T>(captured: T | null, live: T | undefined): T | undefined {
  return captured ?? live;
}

/** The drafts still worth holding: a draft that changes nothing and reads exactly as its key's value would in its unit
 * is dropped, so reverting an edit leaves no draft behind. */
export function pruneDrafts(
  rows: readonly HubSettingRow[],
  drafts: Readonly<Record<string, SettingDraft>>,
  units: Readonly<Record<string, number>>,
): Readonly<Record<string, SettingDraft>> {
  const kept: Record<string, SettingDraft> = {};
  for (const f of groupsOf(rows, drafts, units).flatMap((g) => g.fields)) {
    const draft = drafts[f.spec.key];
    if (draft === undefined) continue;
    if (f.dirty || draft.text !== textOf(f.spec, f.row.value, draft.unit)) kept[f.spec.key] = draft;
  }
  return kept;
}

/** The page's edit state after one draft: the draft added, the drafts pruned, the unit remembered, and the read held
 * while any draft remains — released, so the live read shows again, once none does. */
export function withDraft<B extends { readonly settings: readonly HubSettingRow[] }>(
  state: { readonly base: B | null; readonly drafts: Readonly<Record<string, SettingDraft>>; readonly units: Readonly<Record<string, number>> },
  key: string,
  draft: SettingDraft,
): { captured: B | null; drafts: Readonly<Record<string, SettingDraft>>; units: Readonly<Record<string, number>> } {
  const units = { ...state.units, [key]: draft.unit };
  const drafts = pruneDrafts(state.base?.settings ?? [], { ...state.drafts, [key]: draft }, units);
  return { captured: Object.keys(drafts).length === 0 ? null : state.base, drafts, units };
}
