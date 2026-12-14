// The shape of a hub setting's description: its title, prose, and the control it is edited through.

/** A unit a number may be typed in, and how many of the key's base unit one of it holds. */
export interface SettingUnit {
  readonly label: string;
  readonly factor: number;
}

export interface SettingChoice {
  readonly value: string;
  readonly label: string;
  readonly description: string;
}

export type SettingKind =
  | { readonly type: 'bool'; readonly on: string; readonly off: string }
  | { readonly type: 'enum'; readonly choices: readonly SettingChoice[] }
  | {
      readonly type: 'number';
      readonly integer: boolean;
      readonly min: number;
      /** Inclusive when set. */
      readonly max?: number;
      /** The key's base unit, as the raw-value hint names it. */
      readonly base: string;
      /** Units the value may be typed in, smallest first; absent for a plain count. */
      readonly units?: readonly SettingUnit[];
    }
  | { readonly type: 'set'; readonly choices: readonly SettingChoice[] }
  | { readonly type: 'json' };

export interface SettingSpec {
  readonly key: string;
  readonly title: string;
  readonly prose: string;
  readonly kind: SettingKind;
}

export interface SettingGroupSpec {
  readonly id: string;
  readonly title: string;
  readonly intro: string;
  readonly settings: readonly SettingSpec[];
}

const KIB = 1024;
const MIB = KIB * KIB;
const GIB = MIB * KIB;
export const SECOND_UNITS: readonly SettingUnit[] = [
  { label: 'seconds', factor: 1 },
  { label: 'minutes', factor: 60 },
  { label: 'hours', factor: 3600 },
  { label: 'days', factor: 86400 },
];
export const BYTE_UNITS: readonly SettingUnit[] = [
  { label: 'KiB', factor: KIB },
  { label: 'MiB', factor: MIB },
  { label: 'GiB', factor: GIB },
];

// Control builders the catalog declares each setting's kind with.
export const seconds = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'seconds', units: SECOND_UNITS });
export const bytes = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'bytes', units: BYTE_UNITS });
export const count = (min: number, base: string): SettingKind => ({ type: 'number', integer: true, min, base });

export const WARN_ENFORCE = (subject: string): SettingKind => ({
  type: 'enum',
  choices: [
    { value: 'warn', label: 'Warn', description: `When the ${subject} fails, the hub records it in its log and accepts the work anyway.` },
    { value: 'enforce', label: 'Enforce', description: `When the ${subject} fails, the hub turns the work away.` },
  ],
});
