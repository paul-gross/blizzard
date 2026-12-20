import type { CommandHint } from 'fleet/core';

/** The hub and tenant a shown command acts on; `null` where the board does not know one. */
export interface CommandTarget {
  readonly hubUrl: string | null;
  readonly tenantId: string | null;
}

export const UNKNOWN_TARGET: CommandTarget = { hubUrl: null, tenantId: null };

/** An operand the reader fills in, shown as `<name>`. */
export interface Placeholder {
  readonly placeholder: string;
}

export function placeholder(name: string): Placeholder {
  return { placeholder: name };
}

const HUB_NEED = 'Set public_url in the hub configuration to fill in <hub>.';
const TENANT_NEED = 'Choose a tenant to fill in <tenant-id>.';

/** `word` as a POSIX shell reads it back unchanged. */
export function shellWord(word: string): string {
  return /^[\w@%+=:,./-]+$/.test(word) ? word : `'${word.replaceAll("'", `'\\''`)}'`;
}

/**
 * A `winter hub` command naming its hub and tenant, so a client with other defaults still acts on what the board shows.
 * `hubWide` is for the commands that act on the whole hub, which take no tenant.
 */
export function hubCommand(
  label: string,
  words: readonly (string | Placeholder)[],
  target: CommandTarget,
  options: { readonly hubWide?: boolean } = {},
): CommandHint {
  const all: (string | Placeholder)[] = ['winter', 'hub', ...words];
  const needs: string[] = [];
  if (!options.hubWide) {
    all.push('--tenant', target.tenantId ?? placeholder('tenant-id'));
    if (target.tenantId === null) needs.push(TENANT_NEED);
  }
  all.push('--hub-url', target.hubUrl ?? placeholder('hub'));
  if (target.hubUrl === null) needs.push(HUB_NEED);
  return {
    label,
    command: all.map((word) => (typeof word === 'string' ? shellWord(word) : `<${word.placeholder}>`)).join(' '),
    runnable: all.every((word) => typeof word === 'string'),
    needs,
  };
}
