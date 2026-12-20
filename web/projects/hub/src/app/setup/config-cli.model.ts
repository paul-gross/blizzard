import type { CommandHint } from 'fleet/core';
import type { ViewportMode } from 'fleet/viewport';

import { type CommandTarget, hubCommand, placeholder, type Placeholder } from '../core/hub-command.model';

/** The record kinds the Setup surfaces own — the ones a detail here shows a command for. */
export type SetupRecordKind = 'work_source' | 'repository' | 'forge' | 'credential' | 'secret';

/** The `winter hub` command that changes a record of each such kind. */
const CLI_CHANGE_PATH: Record<SetupRecordKind, readonly [string, string]> = {
  work_source: ['source', 'edit'],
  repository: ['repo', 'edit'],
  forge: ['forge', 'edit'],
  credential: ['credential', 'edit'],
  secret: ['secret', 'set'],
};

/** An edit states at least one field; its name stands for whichever the reader means to change. */
const EDIT_FIELD: readonly (string | Placeholder)[] = ['--name', placeholder('name')];

/** The command that changes the record `kind` + `name` names — `name` is what the command takes: a
 * repository's, work source's or credential's slug, a secret's name. */
export function cliChangeCommand(kind: SetupRecordKind, name: string, target: CommandTarget): CommandHint {
  const path = CLI_CHANGE_PATH[kind];
  return path[1] === 'edit'
    ? hubCommand('Change a field, such as its name, with', [...path, name, ...EDIT_FIELD], target)
    : hubCommand('Change it with', [...path, name], target);
}

/**
 * The command a record detail shows in place of its write controls — on a phone
 * only, where the surfaces are read-only. `null` on a desktop, with no record, and
 * for a built-in record, which nothing changes.
 */
export function detailCliCommand(
  mode: ViewportMode,
  kind: SetupRecordKind,
  record: { readonly name: string; readonly built_in?: boolean } | string | null | undefined,
  target: CommandTarget,
): readonly CommandHint[] | null {
  if (mode !== 'mobile' || !record) return null;
  if (typeof record === 'string') return [cliChangeCommand(kind, record, target)];
  return record.built_in ? null : [cliChangeCommand(kind, record.name, target)];
}
