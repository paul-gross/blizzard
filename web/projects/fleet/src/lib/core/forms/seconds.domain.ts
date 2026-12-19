/** The number spelling every client of the hub accepts: a plain decimal, no digit separators or base prefixes. */
const DECIMAL = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

/**
 * A decimal number of seconds, or `null` when the text is not one: blank, whitespace, a separator, a base prefix, or
 * overflow. A sign is read, so field-specific bounds apply afterwards.
 */
export function readSeconds(text: string): number | null {
  if (!DECIMAL.test(text)) return null;
  const seconds = Number(text);
  return Number.isFinite(seconds) ? seconds : null;
}
