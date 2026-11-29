// bzh:frontend-open-vocabulary — how the domain holds a scalar value from a vocabulary a newer server may extend; no
// wire, no Angular.

/** A vocabulary value this build does not know, carried as the server sent it so it renders, and resends, as itself. */
export interface Unknown {
  readonly kind: 'unknown';
  readonly raw: string;
}

/** A scalar vocabulary value as the domain holds it: a word this build knows, or an {@link Unknown} raw word. */
export type Open<K extends string> = K | Unknown;

/** `raw`, a value this build does not know, held as an {@link Unknown}. */
export function openUnknown(raw: string): Unknown {
  return { kind: 'unknown', raw };
}

/** The word `value` names, as the server spells it: a known word itself, an unknown one raw. */
export function openWord<K extends string>(value: Open<K>): string {
  return typeof value === 'string' ? value : value.raw;
}
