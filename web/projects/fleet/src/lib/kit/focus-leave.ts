/**
 * Whether a `focusout` took focus out of a control: its `relatedTarget` is outside every region that counts as the
 * control — the host, plus any region rendered outside it (a popup in an overlay). A `focusout` naming no
 * `relatedTarget` left the control.
 */
export function focusLeft(event: FocusEvent, ...regions: readonly (Node | null | undefined)[]): boolean {
  const next = event.relatedTarget as Node | null;
  return !next || !regions.some((region) => region?.contains(next));
}
