import type { MarkOwner } from './fleet-marks';

/** One stretch of a line of names: plain text, or a name whose owner may carry a mark. */
export interface NamePart {
  readonly text: string;
  /** Whose name this is, by kind and id; absent for a separator, a status word, or a name with no owner to look up. */
  readonly of?: { readonly owner: MarkOwner; readonly id: string };
  /** The original name's owner when an overriding mark is absent. */
  readonly fallback?: NamePart['of'];
}

/** The part naming `id` as `text`; plain text where the id is not known. */
export function namePart(owner: MarkOwner, id: string | null | undefined, text: string): NamePart {
  return id ? { text, of: { owner, id } } : { text };
}

/** The line in words — every name in full, for a tooltip or an accessible name. */
export function namePartsText(parts: readonly NamePart[]): string {
  return parts.map((part) => part.text).join('');
}
