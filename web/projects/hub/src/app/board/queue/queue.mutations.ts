import { inject } from '@angular/core';
import { QueryClient, injectMutation } from '@tanstack/angular-query-experimental';

import {
  type BacklogPeekResponse,
  type PlacementRequest,
  type QueuePeekResponse,
  placeInBacklogApiBacklogPlacementPost,
  placeInQueueApiQueuePlacementPost,
} from 'fleet/hub-api';
import { laneMoveScopeId, repositionBacklogMutationKey, repositionQueueMutationKey } from '../../core/mutation-keys';
import { hubBacklogKey, hubChunksKey, hubQueueKey } from '../../core/query-keys';

/** The placement a reorder asks the hub for, one of the generated request's intents. */
export type Placement = PlacementRequest['placement'];

/** Place a chunk by `placement`. `afterChunkId` is the rendered neighbour it was dropped below —
 * `null` at the top edge — which the pending fold anchors on until the hub answers. Shared by both
 * {@link injectRepositionQueueMutation} (the ready queue) and {@link injectRepositionBacklogMutation}
 * (the backlog): the two routes take the same shape (`bzh:ranking-is-per-list`). */
export interface RepositionVars {
  readonly chunkId: string;
  readonly afterChunkId: string | null;
  readonly placement: Placement;
}

/**
 * `POST /api/queue/placement` — a single-chunk placement by intent, through the generated client
 * (bzh:generated-client).
 *
 * Sends exactly the one placement and lets the hub decide it — never an order composed from the
 * cached queue, and never a retry with another intent on refusal. On settle it invalidates the
 * queue and the fleet list, so a refused placement refetches the lane.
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
        body: { chunk_id: vars.chunkId, placement: vars.placement },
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
        body: { chunk_id: vars.chunkId, placement: vars.placement },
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
