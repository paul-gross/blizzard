import { urgencyPill } from '../../core/urgencies.model';
import { ChunkCard, ChunkCardProgress } from 'fleet/chunk-card';
import { ChunkUrgency, type ChunkControl } from 'fleet/chunk-detail';
import { type Urgency, type Lane, laneTone } from 'fleet/core';
import { KitBeacon, type Tone, toneColor } from 'fleet/kit';
import { ChangeDetectionStrategy, Component, computed, input, output, signal } from '@angular/core';
import { CdkDrag, type CdkDragDrop, CdkDropList } from '@angular/cdk/drag-drop';

import { type BoardCard, boardCardView } from '../board-card/board-card-view.model';
import { BoardCardSkeleton } from '../board-card/board-card-skeleton';
import { NodeStrip } from '../node-strip/node-strip';
import { showsNodeStrip } from '../node-strip/node-strip.model';
import { ReorderGrip } from '../reorder-grip/reorder-grip';
import { resolveDrop } from './board-drop.model';

/**
 * Which hub-ranked list a reorder targets — the READY queue or the BACKLOG
 * (`not_ready`) list, ranked independently (`bzh:ranking-is-per-list`). Named
 * off {@link Lane.key} ('ready'/'notready') rather than a bespoke vocabulary, so
 * a container can route the event straight to the matching mutation.
 */
export type BoardReorderList = 'ready' | 'notready';

/**
 * A single-chunk reorder within one list — `chunkId` dropped between the rendered neighbours
 * `afterChunkId` (above it, `null` at the top edge) and `beforeChunkId` (below it, `null` at the
 * bottom edge). The column knows no lens, so these are only the neighbours as drawn; the
 * container turns them into the placement the hub is asked for. `list` names which of the two
 * lists this move belongs to, so a container with both lanes armed can route it to the right
 * mutation.
 */
export interface BoardReposition {
  readonly chunkId: string;
  readonly afterChunkId: string | null;
  readonly beforeChunkId: string | null;
  readonly list: BoardReorderList;
}

/**
 * A card dropped into the other ranked list — `chunkId` leaves `from` for `to`, landing immediately
 * after `afterChunkId` in the destination, or at its very top when that is `null`. The container
 * turns it into a promote (into READY) or a demote (into BACKLOG).
 */
export interface BoardLaneMove {
  readonly chunkId: string;
  readonly afterChunkId: string | null;
  readonly from: BoardReorderList;
  readonly to: BoardReorderList;
}

/** The DOM id of a ranked lane's drop list — what the other lane's list connects to. */
export function laneDropId(list: BoardReorderList): string {
  return `board-drop-${list}`;
}

/**
 * One board column — a lane's engraved head (label, occupancy beacon, count)
 * over its card list.
 *
 * {@link reorderControls} arms READY and BACKLOG's drag-and-drop branches. Every
 * other lane renders a plain, undraggable list, so `cdkDropList`/`cdkDrag` never
 * reach markup that has no reorder to express. Armed cards carry a decorative grip;
 * the wrapper remains the whole-card drag target.
 *
 * Presentational: every value is a plain input and every action leaves as an
 * output for a container to write.
 */
@Component({
  selector: 'app-board-column',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [BoardCardSkeleton, ChunkCard, ChunkCardProgress, ChunkUrgency, CdkDrag, CdkDropList, KitBeacon, NodeStrip, ReorderGrip],
  host: { '[attr.data-col]': 'column().key' },
  templateUrl: './board-column.html',
  styleUrl: './board-column.css',
})
export class BoardColumn {
  readonly urgencies = input<readonly Urgency[]>([]);
  /** Each banner urgency's image-mark URL by urgency id, read by the page. */
  readonly urgencyIconUrls = input<Readonly<Record<string, string | undefined>>>({});
  readonly chunkControl = input<ChunkControl | null>(null);
  protected urgencyDetail(chunkId: string) {
    const card = this.cardsById().get(chunkId)!;
    return { chunk_id: chunkId, terminal: card.terminal, urgency: card.urgency ? { urgency_id: card.urgency.id, slug: card.urgency.slug } : null };
  }
  protected urgencyFor(chunkId: string): Urgency | null {
    const card = this.cardsById().get(chunkId);
    return card ? urgencyPill({ urgency: card.urgency ?? null, terminal: card.terminal }, this.urgencies()) : null;
  }
  protected readonly policyOpen = signal(false);

  /** The lane this column renders — its key, engraved label, and stat label. */
  readonly column = input.required<Lane>();

  /** The lane's cards, already in the order they should render. */
  readonly cards = input<readonly BoardCard[]>([]);

  /** How many card skeletons stand in for the lane's cards while the chunk read is loading —
   * 0 once it has answered. */
  readonly skeletons = input(0);

  /** Each card as the fleet card draws it. */
  protected readonly views = computed(() => this.cards().map((card) => boardCardView(card)));

  protected readonly cardsById = computed(() => new Map(this.cards().map((card) => [card.chunkId, card])));

  /** The cards mid-graph, by chunk id — each carries the graph-progress strip in its cost row. */
  protected readonly strips = computed(() => new Map(this.cards().filter(showsNodeStrip).map((card) => [card.chunkId, card])));

  /** One index per skeleton, for the template's loop. */
  protected readonly skeletonIndexes = computed(() => Array.from({ length: this.skeletons() }, (_, i) => i));

  /** The lane's all-time count, or null before the counts read resolves — the head
   * withholds the number rather than show the card list's length, which the board's
   * window truncates. */
  readonly count = input<number | null>(null);

  /** The head's policy explanation, or `null` for none. */
  readonly headTitle = input<string | null>(null);

  /** The chunk whose detail fills the dock, or null — its card carries the highlight. */
  readonly selectedChunkId = input<string | null>(null);

  /** Every chunk id with an open decision — each such card carries the `gate` marker. */
  readonly gatedChunkIds = input<ReadonlySet<string>>(new Set());

  /** Whether this lane carries reordering — set for READY and BACKLOG alike:
   * both lists rank independently (`bzh:ranking-is-per-list`) and both are
   * operator-reshapeable. */
  readonly reorderControls = input(false);

  /** Whether the current identity may promote a backlog chunk (`chunk:control`),
   * forwarded to each card. */
  readonly canControl = input(false);

  /** Whether the current identity may reorder the ready queue and backlog
   * (`queue:reorder`), combined with {@link reorderControls} to
   * arm this lane's drag-and-drop. */
  readonly canReorder = input(false);

  /** Emitted with a chunk id when its card is activated — fills the detail dock. */
  readonly selectChunk = output<string>();

  /** Emitted when a card is dropped somewhere new — the anchor it landed after,
   * tagged with which list ({@link BoardReorderList}) the move belongs to. */
  readonly reposition = output<BoardReposition>();

  /** Emitted when a card from the other ranked list is dropped here. */
  readonly laneMove = output<BoardLaneMove>();

  /** This lane's drop list id, and the other ranked lane's the list connects to while
   * {@link crossLane} holds — none otherwise, so a board without both permissions has no
   * connected lists. */
  protected readonly dropId = computed(() => laneDropId(this.list));
  protected readonly connectedTo = computed<string[]>(() =>
    this.crossLane() ? [laneDropId(this.list === 'ready' ? 'notready' : 'ready')] : [],
  );

  /** Whether a card may cross between READY and BACKLOG — a demote or promote
   * (`chunk:control`) from lists that exist at all (`queue:reorder`). */
  protected readonly crossLane = computed(() => this.reorderControls() && this.canReorder() && this.canControl());

  /** The count's color — its lane's tone. */
  protected readonly countColor = computed(() => toneColor(laneTone(this.column().key)));

  /** The beacon tone for an occupied lane's header, or null for the quiet lanes: the
   * lanes with work in flight, parked on a human, or escalated beacon, in their lane's tone. */
  protected readonly blink = computed<Tone | null>(() => {
    const key = this.column().key;
    return key === 'running' || key === 'waiting' || key === 'needs' ? laneTone(key) : null;
  });

  /** This lane's own reorder list tag, derived from {@link Lane.key}. Only meaningful
   * when {@link reorderControls} is armed (READY or BACKLOG); asserted rather
   * than defaulted, since a lane with no reorder never reads this. */
  private get list(): BoardReorderList {
    const key = this.column().key;
    if (key === 'ready' || key === 'notready') return key;
    throw new Error(`board column ${key} has no reorder list`);
  }

  /** A dropped card, resolved (`resolveDrop`) to the anchor it now sits after, tagged with this
   * lane's {@link list}. A drop that changed nothing writes nothing. */
  protected dropped(event: CdkDragDrop<unknown>): void {
    const ids = this.cards().map((card) => card.chunkId);
    const crossed = event.previousContainer !== event.container;
    const resolved = resolveDrop(this.list, ids, {
      chunkId: crossed ? String(event.item.data) : ids[event.previousIndex],
      previousIndex: event.previousIndex,
      currentIndex: event.currentIndex,
      crossed,
    });
    if (resolved?.kind === 'lane') this.laneMove.emit(resolved.move);
    if (resolved?.kind === 'reposition') this.reposition.emit(resolved.move);
  }

}
