/** How a save ended, for a form: it either succeeded, or was refused with a message per draft field and an
 * optional form-level line for what no field owns. A service answers this for every refusal and never throws one. */
export type SaveOutcome<D> =
  | { readonly ok: true }
  | {
      readonly ok: false;
      readonly fields: Partial<Record<keyof D, string>>;
      readonly form: string | null;
    };

/** A draft as a request, or the field errors that stop it from being one. */
export type DraftRequest<D, R> =
  | { readonly ok: true; readonly request: R }
  | { readonly ok: false; readonly fields: Partial<Record<keyof D, string>> };

/**
 * The one line a refused save shows: the form-level message, else the first field message present in enumeration
 * order, else `fallback`. An empty string is a message, and is answered as it stands.
 */
export function refusalLine<D>(outcome: Extract<SaveOutcome<D>, { ok: false }>, fallback: string): string {
  const messages = Object.values(outcome.fields) as (string | undefined)[];
  return outcome.form ?? messages.find((message) => message !== undefined) ?? fallback;
}

/** How one concept's refusals reach its draft fields. */
export interface RefusalMap<D> {
  /** A hub field path, normalized (see `readRefusal`), to the draft field it concerns; null when none does. */
  readonly field: (path: string) => keyof D | null;
  /** A problem `type` that concerns one field though it carries no path, such as a slug already taken. */
  readonly kinds: Readonly<Record<string, keyof D>>;
}
