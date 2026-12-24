import {
  cardShowsStatus,
  cardStatusWord,
  type ChunkCardBlocked,
  type ChunkCardView,
  type ChunkLanding,
  finishedWord,
  stepLabel,
  type WorkLine,
} from 'fleet/chunk-card';
import { type ChunkDetailAggregate } from 'fleet/chunk-page';
import { compactRef, domainStatusLane, domainStatusTone, formatCost, hasCostFigure, type LaneStatus, namePartsText, openWord, runnerBoardNameParts, runnerBoardParts, runnerTitle, type UrgencyReference } from 'fleet/core';
import type { BoardChunk } from '../../core/chunks.model';
import type { FlowPlaceLine } from '../../core/flow-place.model';
import type { GraphProgressNode } from '../../core/chunks.domain';
import { graphStepParts, STEP_RUNNER_SEP } from '../../core/step-label';

/** One rendered board card — the derived-status view of a chunk. */
export interface BoardCard {
  readonly chunkId: string;
  readonly shortId: string;
  readonly status: string;
  readonly laneStatus: LaneStatus;
  /** The hub's `ChunkSummary.terminal` — the card sits in the DONE lane exactly when set. */
  readonly terminal: boolean;
  readonly urgency?: UrgencyReference | null;
  /** The hub's `ChunkSummary.promotable` — a promote would write a promotion; gates Promote. */
  readonly promotable: boolean;
  /** The node's human graph name (`build`, `review`); falls back to the raw id. */
  readonly node: string;
  /** The raw `nd_` ULID, kept reachable as the node label's tooltip. */
  readonly nodeId: string;
  /** The mint of the graph the chunk is pinned to, from `ChunkSummary.graph_id`. */
  readonly graphId: string;
  /** The chunk's graph's name, from `ChunkSummary.graph_name` — null when unresolvable. */
  readonly graphName: string | null;
  /** The chunk's progress through its graph, from `ChunkSummary.graph_progress` — the strip it carries. */
  readonly graphProgress: readonly GraphProgressNode[];
  /** The chunk's work items as label-and-title pairs, in pointer order (`workLines`). */
  readonly workLines: readonly WorkLine[];
  /** Whether the chunk's work items have been read — until then each title holds a skeleton. */
  readonly itemsRead: boolean;
  /** The chunk's derived spend total, from `ChunkSummary.cost`. */
  readonly costUsd: number;
  /** Whether {@link costUsd} is a lower bound, never presented as exact — `UsageTotal`'s
   * `cost_partial`. */
  readonly costPartial: boolean;
  /** The chunk's derived spend estimate, from `ChunkSummary.cost.estimated_cost_usd` —
   * `null` iff no summed row reported one. Already included in {@link costUsd}. */
  readonly estimatedCostUsd: number | null;
  /** The chunk's derived completion instant, from `ChunkSummary.completed_at`
   * — null for every non-terminal status. */
  readonly completedAt: string | null;
  /** The blocked marking, from `ChunkSummary.blocked` through {@link chunkBlocked} — null for every card outside
   * `not_ready`/`ready` (`blizzard-context:/domain/work/statuses.md`), and for one inside it with no standing edge. */
  readonly blocked: ChunkCardBlocked | null;
  readonly openPrs?: readonly ChunkDetailAggregate['open_prs'][number][];
  readonly landedRepos?: readonly ChunkDetailAggregate['landed_repos'][number][];
  /** Some but not all of the chunk's repos landed, from `ChunkSummary.landed_count` of `landing_total`, else `null`. */
  readonly landing?: ChunkLanding | null;
  readonly awaitingExternalMerge?: boolean;
  /** The chunk's place on each flow its open submission holds, from `ChunkSummary.flow_places` — one line per flow,
   * `landing on blizzard/master` or `3rd on blizzard/master`. */
  readonly flowPlaces?: readonly FlowPlaceLine[];
  /** The chunk's project's display name, from `ChunkSummary.project_name`. */
  readonly projectName?: string | null;
  /** The chunk's project's palette color, joined from the projects list by `ChunkSummary.project_id` — `null` until
   * that list is read or when the project is unknown. */
  readonly projectColor?: string | null;
  /** The runner holding the chunk, from `ChunkSummary.runner_id` — null when none does. */
  readonly runnerId?: string | null;
  /** The runner holding the chunk's name, from `ChunkSummary.runner_name` — null when none holds it or it is unnamed. */
  readonly runnerName?: string | null;
  /** The host the holding runner runs on, joined from the host registry by `ChunkSummary.runner_id` — null when no
   * runner holds the chunk or its host is unknown. */
  readonly hostName?: string | null;
}

/**
 * A board chunk's blocked marking as a card and a glance row draw it, or `null` for a chunk with none. The one
 * place the blocker's status is looked up: the blocker is itself a chunk on the board, so `statusById` answers without a
 * second read. The state is named only when exactly one known chunk blocks; a blocker absent from the lookup degrades to
 * its ref alone.
 */
export function chunkBlocked(
  blocked: BoardChunk['blocked'],
  statusById: ReadonlyMap<string, string>,
): ChunkCardBlocked | null {
  if (!blocked) return null;
  const count = blocked.unmet_count;
  return {
    label: count > 1 ? `${count} chunks` : compactRef(blocked.prerequisite_chunk_id),
    counted: count > 1,
    title: blocked.prerequisite_chunk_id,
    state: count === 1 ? (statusById.get(blocked.prerequisite_chunk_id) ?? null) : null,
  };
}

/** Whether the card draws its delivery block: whenever some but not all of its repos landed, ended or not, so the
 * count shows in every lane; otherwise only in the lanes where a chunk's delivery is in flight (RUNNING, WAIT/HUMAN,
 * NEEDS HUMAN), and only when there is an open PR to link, a merge to await, or a place on a flow. Landed commits never
 * show here — the chunk detail owns the full history. */
function showsDelivery(card: BoardCard): boolean {
  if (card.landing) return true;
  const lane = domainStatusLane(openWord(card.laneStatus));
  return (
    !card.terminal &&
    (lane === 'running' || lane === 'waiting' || lane === 'needs') &&
    !!(card.openPrs?.length || card.awaitingExternalMerge || card.flowPlaces?.length)
  );
}

/** The step's hover text: the full label the card clips, with the raw node id beside it when the label is a name
 * rather than that id. */
function stepTitle(label: string, nodeId: string): string | null {
  return nodeId && nodeId !== label ? `${label} (${nodeId})` : label || null;
}

/** Which shared component a view feeds: the lane grid's card, or the list view's row. */
export type BoardCardSurface = 'card' | 'row';

/**
 * A board card as the fleet card and list row draw it. Its tone is the status's (`STATUS_TONE`). The status word is
 * said only where it says more than the lane — never in the DONE lane, whose step already says it; a stopped chunk's
 * step is the status word, its last node being noise once it has stopped. The completion stamp is a done-lane card's
 * alone, and the blocked marking names the blocker's own status only when exactly one chunk blocks this one — a count
 * names no single chunk.
 *
 * A node step is prefixed with its graph's name (`adv-dwf/pre-release`) when the hub names that graph. On the card, whose
 * step row is the only place the holder is named, the holding runner follows it as the mobile card writes it
 * (`adv-dwf/pre-release · xps/r-claude`); the list row names the holder in a cell of its own. The hover text spells every
 * name out, whatever marks stand in for them on the line.
 */
export function boardCardView(card: BoardCard, surface: BoardCardSurface = 'card'): ChunkCardView {
  const { runnerId, runnerName, hostName } = card;
  const label = graphStepParts(card, stepLabel(card.status, card.node));
  const step =
    surface === 'card' && runnerId
      ? [...label, { text: STEP_RUNNER_SEP }, ...runnerBoardNameParts(runnerId, runnerName, hostName)]
      : label;
  return {
    chunkId: card.chunkId,
    shortId: card.shortId,
    status: card.status,
    tone: domainStatusTone(openWord(card.laneStatus)),
    statusWord: !card.terminal && cardShowsStatus(card.status) ? cardStatusWord(card.status) : null,
    step,
    stepTitle: stepTitle(namePartsText(step), card.nodeId),
    workLines: card.workLines,
    itemsRead: card.itemsRead,
    holder: runnerId ? { runnerId, ...runnerBoardParts(runnerId, runnerName, hostName), title: runnerTitle(runnerId, runnerName, hostName) } : null,
    blocked: card.blocked,
    showsDelivery: showsDelivery(card),
    places: (card.flowPlaces ?? []).map((place) => ({ key: place.flowId, text: place.text, tone: place.tone, title: place.flowId })),
    // An ended chunk waits on no merge, though its count and PR links stay.
    awaitingExternalMerge: !card.terminal && card.awaitingExternalMerge,
    openPrs: card.openPrs,
    landedRepos: card.landedRepos,
    landing: card.landing ?? null,
    cost: hasCostFigure(card.costUsd, card.estimatedCostUsd, card.costPartial)
      ? formatCost(card.costUsd, card.estimatedCostUsd, card.costPartial)
      : null,
    completedAt: card.terminal ? card.completedAt : null,
    finishedWord: finishedWord(card.status),
    promotable: card.promotable,
    projectName: card.projectName,
    projectColor: card.projectColor,
  };
}
