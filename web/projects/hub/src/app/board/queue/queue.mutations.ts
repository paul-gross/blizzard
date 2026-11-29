import { inject } from '@angular/core';
import { QueryClient, injectMutation } from '@tanstack/angular-query-experimental';

import {
  type BacklogPeekResponse,
  type PlacementRequest,
  type QueuePeekResponse,
  placeInBacklogApiBacklogPlacementPost,
  placeInQueueApiQueuePlacementPost,
} from 'fleet/hub-api';
import { type BoardPlacement } from './queue.domain';
import { laneMoveScopeId, repositionBacklogMutationKey, repositionQueueMutationKey } from '../../core/mutation-keys';
import { hubBacklogKey, hubChunksKey, hubQueueKey } from '../../core/query-keys';

/** Place `chunkId` by `placement`; `afterChunkId` is the chunk it is shown just below, `null` at the top. */
export interface RepositionVars {
  readonly chunkId: string;
  readonly afterChunkId: string | null;
  readonly placement: BoardPlacement;
}

function toPlacementRequest(placement: BoardPlacement): PlacementRequest['placement'] {
  if (placement.kind === 'front') return { kind: 'front' };
  if (placement.kind === 'after') return { kind: 'after', anchor_chunk_id: placement.anchorChunkId };
  if (placement.kind === 'before') return { kind: 'before', anchor_chunk_id: placement.anchorChunkId };
  if (placement.kind === 'between') {
    return { kind: 'between', after_chunk_id: placement.afterChunkId, before_chunk_id: placement.beforeChunkId };
  }
  return { kind: 'gap', after_chunk_id: placement.afterChunkId, before_chunk_id: placement.beforeChunkId };
}

/**
 * `POST /api/queue/placement` — a single-chunk placement by intent, through the generated client
 * (bzh:generated-client). On settle it invalidates the queue and the fleet list, so a refused
 * placement refetches the lane. Pinned by `queue.mutations.spec.ts`: "posts only the single
 * placement, never an order composed from the cached queue" and "refetches a refused placement
 * and sends no second request".
 */
export function injectRepositionQueueMutation(onError?: (error: Error) => void) {
  const queryClient = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: repositionQueueMutationKey,
    // QueryClient-wide, so rapid drags remain ordered across component remounts.
    // A queued mutation is still pending, so its requested position renders now.
    scope: { id: laneMoveScopeId },
    mutationFn: async (vars: RepositionVars): Promise<QueuePeekResponse> => {
      const { data, error } = await placeInQueueApiQueuePlacementPost({
        body: { chunk_id: vars.chunkId, placement: toPlacementRequest(vars.placement) },
        throwOnError: false,
      });
      if (error) throw error;
      return data!;
    },
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: hubQueueKey }),
        queryClient.invalidateQueries({ queryKey: hubChunksKey }),
      ]),
    ...(onError === undefined ? {} : { onError }),
  }));
}

/**
 * `POST /api/backlog/placement` — the backlog's own single-chunk placement, the `not_ready`-list
 * counterpart of {@link injectRepositionQueueMutation} (`bzh:ranking-is-per-list`), reusing
 * {@link RepositionVars}. On settle invalidates the backlog read and the fleet list; the live
 * stream also fires `queue-changed`, so this is belt-and-braces.
 */
export function injectRepositionBacklogMutation(onError?: (error: Error) => void) {
  const queryClient = inject(QueryClient);
  return injectMutation(() => ({
    mutationKey: repositionBacklogMutationKey,
    scope: { id: laneMoveScopeId },
    mutationFn: async (vars: RepositionVars): Promise<BacklogPeekResponse> => {
      const { data, error } = await placeInBacklogApiBacklogPlacementPost({
        body: { chunk_id: vars.chunkId, placement: toPlacementRequest(vars.placement) },
        throwOnError: false,
      });
      if (error) throw error;
      return data!;
    },
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: hubBacklogKey }),
        queryClient.invalidateQueries({ queryKey: hubChunksKey }),
      ]),
    ...(onError === undefined ? {} : { onError }),
  }));
}
