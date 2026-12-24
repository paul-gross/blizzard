import { withPendingUrgencies } from './chunks/urgency.model';
import { injectHubChunkControl } from './chunks/hub-chunk-control';
import type { ChunkUrgencyVars } from './chunks/urgency.mutations';
import { chunkUrgencyMutationKey } from '../core/mutation-keys';
import { injectUrgencyIconUrls } from '../core/urgency-icon.query';
import { injectDomainUrgenciesQuery } from '../core/urgencies.query';
import { bannerUrgencyIcons } from '../core/urgencies.model';
import { boardDonePolicy } from '../core/board-done-policy.model';
import { ChangeDetectionStrategy, Component, computed, inject, InjectionToken, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router } from '@angular/router';
import { map } from 'rxjs';
import { boardLayoutOf, boardLayoutParam, type BoardLayout } from '../core/board-layout.model';
import { BoardShell } from './board-shell/board-shell';
import { TracksPanel } from './tracks/tracks-panel';
import { type BoardLaneMove, type BoardReposition } from './board-shell/board-column';
import { injectChunkUrlSelection, injectHubChunkDetailQuery } from 'fleet/chunk-page';
import {
  asyncState,
  injectRunnerHostNames,
  errorMessage,
  injectPendingMutationVariables,
} from 'fleet/core';
import { type KitAsyncStateValue, KitErrorLine } from 'fleet/kit';
import { ChunkDetail } from './chunk-dock/chunk-detail';
import { StepDrawer } from './tracks/step-drawer';
import { ActivityPanel } from './activity/activity-panel';
import { QuestionsPanel } from './questions/questions-panel';
import { GatesPanel } from './gates/gates-panel';
import { injectBoardDecisionsQuery } from './gates/gates.query';
import { RunnerPanel } from '../runners/runner-panel';
import { FleetSpendPanel } from './fleet-spend/fleet-spend-panel';
import { chunkDeleteMutationKey, demoteChunkMutationKey, promoteChunkMutationKey, repositionBacklogMutationKey, repositionQueueMutationKey } from '../core/mutation-keys';
import { hasPermission, injectMeQuery } from '../core/auth/me.query';
import { type DeleteVars } from './chunks/delete.mutations';
import { injectHubBacklogQuery, injectHubQueueQuery } from './queue/queue.query';
import { injectDomainBoardChunksQuery } from '../core/chunks.query';
import { injectHubChunkCountsQuery } from './chunks/chunk-counts.query';
import { injectDemoteChunkMutation, type DemoteVars } from './chunks/demote.mutations';
import { injectPromoteChunkMutation, type PromoteVars } from './chunks/promote.mutations';
import { injectRepositionBacklogMutation, injectRepositionQueueMutation, type RepositionVars } from './queue/queue.mutations';
import { repositionPlacement } from './queue/queue.domain';
import { foldRepositions, forRankedList, gatedChunkIds, orderedChunkIds, placedMoves, resolveSelectedChunk, withPendingBoardChanges } from './board-page.model';
import { injectProjectFilter } from '../core/project-filter';
import { laneSkeletonCounts, listSkeletonCount } from './board-shell/board-skeletons.model';
import { injectProjectDomainsQuery } from '../core/projects.query';
import { injectBoardWorkItemsQuery } from '../core/work-items/board-work-items.query';
import { injectScrollSelectionIntoView } from '../core/scroll-selection-into-view';
import { injectShowProjectColors, projectColorMap } from '../core/project-lens-colors';

/** The random source the board's loading skeletons draw their counts from — `Math.random`, unless
 * a spec pins it. */
export const BOARD_SKELETON_RANDOM = new InjectionToken<() => number>('BOARD_SKELETON_RANDOM', {
  providedIn: 'root',
  factory: () => Math.random,
});

/**
 * The board route — the two-column mission-control surface:
 *
 * - the **centre** stacks {@link BoardShell} over the always-mounted {@link ChunkDetail}
 *   dock, which is hidden while no card is selected so the board takes the full height;
 * - the **right rail** holds {@link RunnerPanel}, {@link QuestionsPanel},
 *   {@link GatesPanel}, and {@link ActivityPanel}.
 *
 * This page owns the board's writes, since {@link BoardShell} is presentational: the
 * queue and backlog reads feed each lane's order, and lane-tagged reposition events
 * route to the matching list's mutation (`bzh:ranking-is-per-list`).
 *
 * What the dock shows is the URL's `?chunk=…`, read and written through
 * {@link injectChunkUrlSelection}.
 */
@Component({
  selector: 'app-board-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(document:keydown.escape)': 'onEscape($event)' },
  imports: [BoardShell, TracksPanel, ChunkDetail, ActivityPanel, QuestionsPanel, GatesPanel, RunnerPanel, FleetSpendPanel, KitErrorLine, StepDrawer],
  templateUrl: './board-page.html',
  styleUrl: './board-page.css',
})
export class BoardPage {
  /** The board's last operator-action failure — a promote, a demote, or a reorder — or `null`.
   * Reset at the start of every new attempt. */
  protected readonly actionError = signal<string | null>(null);
  protected readonly chunkControl = injectHubChunkControl({
    beginAction: () => this.actionError.set(null),
    fail: (message) => this.actionError.set(message),
  });

  /** The loading skeletons each lane and the list draw — drawn once, so a re-render mid-load
   * never reshuffles them. */
  private readonly skeletonRandom = inject(BOARD_SKELETON_RANDOM);
  protected readonly laneSkeletons = laneSkeletonCounts(this.skeletonRandom);
  protected readonly listSkeletons = listSkeletonCount(this.skeletonRandom);

  protected readonly urgenciesQuery = injectDomainUrgenciesQuery();
  private readonly pendingUrgencies = injectPendingMutationVariables<ChunkUrgencyVars>(chunkUrgencyMutationKey);
  private readonly chunksQuery = injectDomainBoardChunksQuery();
  private readonly countsQuery = injectHubChunkCountsQuery();
  private readonly queueQuery = injectHubQueueQuery();
  private readonly decisionsQuery = injectBoardDecisionsQuery();
  private readonly repositionQueue = injectRepositionQueueMutation((error) =>
    this.actionError.set(errorMessage(error, 'Reorder failed.')),
  );
  private readonly repositionBacklog = injectRepositionBacklogMutation((error) =>
    this.actionError.set(errorMessage(error, 'Reorder failed.')),
  );
  private readonly selection = injectChunkUrlSelection();
  private readonly meQuery = injectMeQuery();

  /** Whether the current identity may promote a backlog chunk (`chunk:control`).
   * Pending resolves to `false`, so the control stays hidden until confirmed. */
  protected readonly canControl = computed(() => hasPermission(this.meQuery.data(), 'chunk:control'));

  /** Whether the current identity may reorder the ready queue or backlog
   * (`queue:reorder`). */
  protected readonly canReorder = computed(() => hasPermission(this.meQuery.data(), 'queue:reorder'));

  /** Whether the current identity may read the backlog (`fleet:view`). Declared before
   * {@link backlogQuery}, whose `enabled` gate reads it during field initialization. */
  private readonly canView = computed(() => hasPermission(this.meQuery.data(), 'fleet:view'));

  /** The backlog's hub-ordered read — the BACKLOG lane's ranking. Gated on
   * {@link canView}, so a board without `fleet:view` never attempts it. */
  private readonly backlogQuery = injectHubBacklogQuery(this.canView);

  /** Promote a backlog chunk into READY — a card dropped across the lanes ({@link moveAcrossLanes}). */
  protected readonly promoteChunk = injectPromoteChunkMutation();

  /** Every chunk id the shared `promoteChunk` mutation is currently in flight for — scoped
   * by variables, since its bare `isPending()` is true while any card is promoting. */
  private readonly pendingPromotes = injectPendingMutationVariables<PromoteVars>(promoteChunkMutationKey);

  /** Demote a ready chunk to the backlog from a cross-lane drop. */
  private readonly demoteChunk = injectDemoteChunkMutation();

  /** Every chunk id (with its requested placement) a demote is currently in flight for. */
  private readonly pendingDemotes = injectPendingMutationVariables<DemoteVars>(demoteChunkMutationKey);

  /** Every reposition the shared `repositionQueue`/`repositionBacklog` mutations are
   * currently in flight for. */
  private readonly pendingRepositionQueue = injectPendingMutationVariables<RepositionVars>(repositionQueueMutationKey);
  private readonly pendingRepositionBacklog = injectPendingMutationVariables<RepositionVars>(
    repositionBacklogMutationKey,
  );

  /** Every chunk id a delete mutation is currently in flight for, read by `mutationKey`
   * since this container does not own the mutation (`bzh:frontend-pending-override`). */
  private readonly pendingDeletes = injectPendingMutationVariables<DeleteVars>(chunkDeleteMutationKey);

  /** The linked chunk's own detail read — it admits a linked chunk the windowed list does not carry. */
  private readonly linkedDetail = injectHubChunkDetailQuery(() => this.selection.chunkId());

  /** The all-time fleet counts the column heads show; `null` until the read resolves. */
  protected readonly counts = computed(() => this.countsQuery.data() ?? null);

  /** The board's chunk list — `done` chunks older than the board window are not in it;
   * empty until the first read resolves. */
  protected readonly donePolicy = computed(() => boardDonePolicy(this.chunksQuery.data()?.pages ?? []));
  protected readonly chunks = computed(() => this.chunksQuery.data()?.chunks ?? []);

  /** Every chunk id with an open decision. */
  protected readonly gatedChunkIds = computed<ReadonlySet<string>>(
    () => gatedChunkIds(this.decisionsQuery.data() ?? []),
  );

  /** The board's async state — derived from the chunks query
   * alone: the queue read only supplies the READY lane's order, so it never
   * gates the board's emptiness. */
  protected readonly boardState = computed<KitAsyncStateValue>(() =>
    asyncState(this.chunksQuery, this.chunks().length === 0),
  );

  /** The ready queue in the hub's dispatch order, as bare ids — the READY lane's ordering. */
  protected readonly readyOrder = computed<readonly string[]>(() =>
    orderedChunkIds(this.queueQuery.data() ?? []),
  );

  /** The backlog in the hub's order, as bare ids — the BACKLOG lane's ordering. */
  protected readonly backlogOrder = computed<readonly string[]>(() =>
    orderedChunkIds(this.backlogQuery.data() ?? []),
  );

  /** {@link chunks} with pending board changes applied (`withPendingBoardChanges`);
   * {@link boardState} and {@link selected} stay off the real list. */
  protected readonly boardChunks = computed(() =>
    withPendingUrgencies(withPendingBoardChanges(this.chunks(), this.pendingPromotes(), this.pendingDeletes(), this.pendingDemotes()), this.pendingUrgencies(), this.urgenciesQuery.data() ?? []),
  );

  /** {@link readyOrder} with pending ready-queue repositions and anchored promotes folded in (`foldRepositions`). */
  protected readonly readyLaneOrder = computed<readonly string[]>(() =>
    foldRepositions(this.readyOrder(), [...this.pendingRepositionQueue(), ...placedMoves(this.pendingPromotes())]),
  );

  /** {@link backlogOrder} with pending backlog repositions and demotes folded in (`foldRepositions`). */
  protected readonly backlogLaneOrder = computed<readonly string[]>(() =>
    foldRepositions(this.backlogOrder(), [...this.pendingRepositionBacklog(), ...placedMoves(this.pendingDemotes())]),
  );

  /** The project lens the lanes are narrowed to, `null` for the whole tenant. */
  private readonly projectFilter = injectProjectFilter();

  /** A READY or BACKLOG card dropped between two rendered neighbours, asked of the hub as the
   * placement the lens calls for (`repositionPlacement`) and routed to the matching list's mutation.
   * A refusal shows in the error line and the lane refetches; it is never retried another way. */
  protected reposition(move: BoardReposition): void {
    this.actionError.set(null);
    const mutation = forRankedList(move.list, this.repositionBacklog, this.repositionQueue);
    mutation.mutate({
      chunkId: move.chunkId,
      afterChunkId: move.afterChunkId,
      placement: repositionPlacement(move.afterChunkId, move.beforeChunkId, this.projectFilter() !== null),
    });
  }

  /** A card dropped into the other ranked list — a promote into READY or a demote into BACKLOG, placed
   * after the anchor it landed on (`null` = the very top). */
  protected moveAcrossLanes(move: BoardLaneMove): void {
    this.actionError.set(null);
    if (move.to === 'ready') {
      this.promoteChunk.mutate(
        { chunkId: move.chunkId, afterChunkId: move.afterChunkId },
        { onError: (error) => this.actionError.set(errorMessage(error, 'Promote failed.')) },
      );
      return;
    }
    this.demoteChunk.mutate(
      { chunkId: move.chunkId, afterChunkId: move.afterChunkId },
      { onError: (error) => this.actionError.set(errorMessage(error, 'Demote failed.')) },
    );
  }

  /** The selected chunk (`resolveSelectedChunk`). The URL param itself is never
   * rewritten, so a link that is merely early still opens its chunk once a read lands. */
  protected readonly selected = computed<string | null>(() =>
    resolveSelectedChunk(this.selection.chunkId(), this.chunks(), this.linkedDetail.data()?.chunk_id),
  );

  constructor() {
    // The picked card or list row stays in view as the dock opens beneath the board.
    injectScrollSelectionIntoView(
      this.selected,
      (id) => `[data-testid="chunk-card"][data-chunk="${id}"], [data-testid="list-row"][data-chunk="${id}"]`,
    );
  }

  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);

  /** The board's layout, the URL's `?layout=list` or `?layout=tracks` — absent is the lane grid. */
  protected readonly layout = toSignal(
    this.route.queryParamMap.pipe(map((params): BoardLayout => boardLayoutOf(params.get('layout')))),
    { initialValue: 'board' as BoardLayout },
  );

  /** The cards or rows rendered by the board and list layouts. */
  protected readonly boardChunkIds = computed<ReadonlySet<string>>(() =>
    new Set(orderedChunkIds(this.boardChunks())),
  );

  /** Switch the layout by writing the URL, keeping every other param (the open chunk among them). */
  protected setLayout(layout: BoardLayout): void {
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { layout: boardLayoutParam(layout) },
      queryParamsHandling: 'merge',
    });
  }

  /** The tenant's projects, shared with the shell's own read of them; the cards take their tint from it. */
  private readonly projectsQuery = injectProjectDomainsQuery();
  private readonly showProjectColors = injectShowProjectColors();

  /** The cards' project colours — none unless they tell projects apart ({@link injectShowProjectColors}). */
  protected readonly projectColors = computed(() =>
    projectColorMap(this.showProjectColors(), this.projectsQuery.data()),
  );

  /** Each runner's host name, which a list row names its runner by. */
  protected readonly runnerHosts = injectRunnerHostNames();

  /** The image marks the board's banners show, read once per digest. */
  protected readonly urgencyIconUrls = injectUrgencyIconUrls(() => bannerUrgencyIcons(this.boardChunks(), this.urgenciesQuery.data()));

  /** Every chunk's work items, read once the chunk list has answered. */
  protected readonly workItems = injectBoardWorkItemsQuery(() => orderedChunkIds(this.boardChunks()), () => this.boardChunks());

  /** Select a chunk — or clear the selection — by writing the URL. A different chunk drops the Tracks layout's
   * `?step=` and `?at=`, which name a step of the chunk it replaces. */
  protected select(chunkId: string | null): void {
    if (chunkId === this.selection.chunkId()) return;
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { chunk: chunkId, step: null, at: null },
      queryParamsHandling: 'merge',
    });
  }

  /** Escape closes the dock, as its ✕ does — unless something else owns the key: a handler that already took it (a
   * kit menu prevents its default), a field being typed in, focus inside an overlay, or an open kit dialog, whose
   * scrim closes on this same Escape and so must spend it alone. */
  protected onEscape(event: Event): void {
    if (!this.selected() || event.defaultPrevented) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), .cdk-overlay-container')) return;
    if (document.querySelector('fleet-kit-dialog .scrim, dialog[open]')) return;
    this.select(null);
  }
}
