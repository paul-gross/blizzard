import { movedItem } from '../../core/array-move';

import type { BoardLaneMove, BoardReorderList, BoardReposition } from './board-column';

/** A drop into one ranked list, as cdk reports it: the dragged chunk, where it sat, where it
 * landed, and whether it came from the other ranked list. */
export interface BoardDrop {
  readonly chunkId: string;
  readonly previousIndex: number;
  readonly currentIndex: number;
  readonly crossed: boolean;
}

/** What a drop asks the hub for: a reorder within the list, or a move into it from the other. */
export type BoardDropMove =
  | { readonly kind: 'reposition'; readonly move: BoardReposition }
  | { readonly kind: 'lane'; readonly move: BoardLaneMove };

/**
 * A drop into `list`, whose chunks render in `ids` order. A drop from the other list is a lane
 * move, anchored on the chunk it now sits after — `null` at the very top. One within the list
 * replays the order on a copy and names the rendered neighbours the chunk ends up between: the
 * one above (`null` at the top edge) and the one below (`null` at the bottom edge). A drop that
 * changed nothing resolves to `null`.
 */
export function resolveDrop(list: BoardReorderList, ids: readonly string[], drop: BoardDrop): BoardDropMove | null {
  if (drop.crossed) {
    return {
      kind: 'lane',
      move: {
        chunkId: drop.chunkId,
        afterChunkId: drop.currentIndex === 0 ? null : ids[drop.currentIndex - 1],
        from: list === 'ready' ? 'notready' : 'ready',
        to: list,
      },
    };
  }
  if (drop.previousIndex === drop.currentIndex) return null;
  const order = movedItem(ids, drop.previousIndex, drop.currentIndex);
  return {
    kind: 'reposition',
    move: {
      chunkId: order[drop.currentIndex],
      afterChunkId: drop.currentIndex === 0 ? null : order[drop.currentIndex - 1],
      beforeChunkId: drop.currentIndex === order.length - 1 ? null : order[drop.currentIndex + 1],
      list,
    },
  };
}
