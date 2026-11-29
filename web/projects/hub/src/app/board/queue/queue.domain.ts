/** A chunk's place in the server-ordered queue or backlog. */
export interface BoardOrderEntry {
  readonly chunk_id: string;
}

/**
 * Where a reorder asks a chunk to land within its list: at the head, beside one anchor, anywhere
 * between two chunks, or in the strict gap between two chunks that must still be adjacent (`null`
 * standing for the list's head or tail).
 */
export type BoardPlacement =
  | { readonly kind: 'front' }
  | { readonly kind: 'after'; readonly anchorChunkId: string }
  | { readonly kind: 'before'; readonly anchorChunkId: string }
  | { readonly kind: 'between'; readonly afterChunkId: string; readonly beforeChunkId: string }
  | { readonly kind: 'gap'; readonly afterChunkId: string | null; readonly beforeChunkId: string | null };

/**
 * The placement for a chunk dropped between the rendered neighbours `above` (`null` at the top edge)
 * and `below` (`null` at the bottom edge). Unlensed, the neighbours are rank neighbours, so it asks
 * for the strict gap between them. Lensed, hidden chunks may rank between them, so it asks to land
 * anywhere between the two, or beside the one neighbour at an edge.
 */
export function repositionPlacement(above: string | null, below: string | null, lensed: boolean): BoardPlacement {
  if (!lensed) return { kind: 'gap', afterChunkId: above, beforeChunkId: below };
  if (above !== null && below !== null) return { kind: 'between', afterChunkId: above, beforeChunkId: below };
  if (below !== null) return { kind: 'before', anchorChunkId: below };
  if (above !== null) return { kind: 'after', anchorChunkId: above };
  return { kind: 'front' };
}
