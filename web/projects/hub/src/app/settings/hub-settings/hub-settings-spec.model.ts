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
