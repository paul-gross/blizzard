import type { CommandHint } from '../../core/command-hint/command-hint.domain';
import type { KitAsyncStateValue } from '../../kit/kit-async-state';

/** The command offered while the page cannot load its chunk; `null` otherwise, or where the daemon names none. */
export function inspectHintsOf(
  state: KitAsyncStateValue,
  chunkId: string | null,
  inspectCommand: ((chunkId: string) => CommandHint) | undefined,
): readonly CommandHint[] | null {
  if (state !== 'error' || chunkId === null || inspectCommand === undefined) return null;
  return [inspectCommand(chunkId)];
}
