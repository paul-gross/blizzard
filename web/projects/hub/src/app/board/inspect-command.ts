import { type Signal, computed } from '@angular/core';
import { inspectHintsOf } from 'fleet/chunk-page';
import type { CommandHint } from 'fleet/core';
import type { KitAsyncStateValue } from 'fleet/kit';

import { injectCommandTarget } from '../core/auth/command-target';
import { hubCommand } from '../core/hub-command.model';

/** Composes the command that reads a chunk from a terminal, at the board's hub and tenant. */
export function injectInspectCommand(): (chunkId: string) => CommandHint {
  const target = injectCommandTarget();
  return (chunkId) => hubCommand('Read it from a terminal:', ['chunk', 'get', chunkId], target());
}

/** That command while the read of `chunkId` has failed, `null` otherwise. */
export function injectInspectHints(
  state: () => KitAsyncStateValue,
  chunkId: () => string | null,
): Signal<readonly CommandHint[] | null> {
  const command = injectInspectCommand();
  return computed(() => inspectHintsOf(state(), chunkId(), command));
}
