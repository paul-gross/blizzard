import type { ViewportMode } from 'fleet/viewport';

/** One CLI command a phone shows in place of a write control, with the words that introduce it. */
export interface CliHint {
  readonly label: string;
  readonly command: string;
}

/** The record kinds the Setup surfaces own — the ones a detail here shows a command for. */
export type SetupRecordKind = 'work_source' | 'repository' | 'forge' | 'credential' | 'secret';

/** The CLI verb that changes a record of each such kind (`contracts/cli/hub.json`). */
const CLI_CHANGE_PATH: Record<SetupRecordKind, string> = {
  work_source: 'blizzard hub source edit',
  repository: 'blizzard hub repo edit',
  forge: 'blizzard hub forge edit',
  credential: 'blizzard hub credential edit',
  secret: 'blizzard hub secret set',
};

/** The command that changes the record `kind` + `name` names — `name` is what the verb takes: a
 * repository's, work source's or credential's slug, a secret's name. */
export function cliChangeCommand(kind: SetupRecordKind, name: string): string {
  return `${CLI_CHANGE_PATH[kind]} ${name}`;
}

/**
 * The command a record detail shows in place of its write controls — on a phone
 * only, where the surfaces are read-only. `null` on a desktop, with no record, and
 * for a built-in record, which no door changes.
 */
export function detailCliCommand(
  mode: ViewportMode,
  kind: SetupRecordKind,
  record: { readonly name: string; readonly built_in?: boolean } | string | null | undefined,
): string | null {
  if (mode !== 'mobile' || !record) return null;
  if (typeof record === 'string') return cliChangeCommand(kind, record);
  return record.built_in ? null : cliChangeCommand(kind, record.name);
}

/** The hints a record detail renders: a lone command reads "Change it with …"; `null` or an empty list shows none. */
export function cliHintsOf(command: string | readonly CliHint[] | null): readonly CliHint[] | null {
  if (command === null) return null;
  if (typeof command === 'string') return [{ label: 'Change it with', command }];
  return command.length > 0 ? command : null;
}
