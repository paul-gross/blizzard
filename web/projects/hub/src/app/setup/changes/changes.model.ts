import type { ConfigFieldChange } from '../../core/config-history/config-history.domain';

/** One change inside an entry's detail. */
export interface ChangeRowVm {
  readonly id: number;
  /** `kind key · op`. */
  readonly title: string;
  /** The changed record's route, or `null` for a kind the board has no surface for. */
  readonly route: readonly string[] | null;
  readonly diff: readonly ConfigFieldChange[];
  /** A change with no field diff (a secret's value replace) renders as the revision
   * step it made, `r{n-1} → r{n}`; `null` for a change with a diff. */
  readonly revisionStep: string | null;
}

/** An entry's detail, as its panel renders it. */
export interface ChangeEntryVm {
  readonly title: string;
  readonly actor: string;
  readonly door: string;
  readonly at: string;
  readonly rows: readonly ChangeRowVm[];
}
