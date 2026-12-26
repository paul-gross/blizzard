import {
  ChangeDetectionStrategy,
  Component,
  booleanAttribute,
  computed,
  input,
  output,
} from '@angular/core';
import { RouterLink } from '@angular/router';

import { WorkRefLink } from 'fleet/chunk-card';
import { type ChunkControl, ChunkUrgency } from 'fleet/chunk-detail';
import { ChunkActionsMenu } from 'fleet/chunk-detail/actions';
import { type ChunkDetailAggregate } from 'fleet/chunk-page';
import { MarkedName, MarkedNames, type NamePart, namePartsText, runnerDisplayParts, runnerTitle } from 'fleet/core';
import { KitCloseButton, KitDotJoin, KitJoinPart, KitRef, KitSwatch } from 'fleet/kit';
import { AppLink } from 'fleet/shell';

type ChunkHeaderDetail = Pick<ChunkDetailAggregate, 'chunk_id' | 'project_name' | 'work_refs' | 'pause' | 'route' | 'terminal' | 'urgency' |
  'pausable' | 'completable' | 'graph_id' | 'current_node_name' | 'current_node_id' | 'delete_refusal' | 'neighborhood'>;

/**
 * The chunk detail dock's header — the chunk's identity (short name, work item, state,
 * and current node), the ⋮ actions menu ({@link ChunkActionsMenu}) wired to the
 * {@link control} port it is handed, and dismiss.
 *
 * Presentational: it emits `dismiss` and fires nothing itself. The status chip renders
 * {@link renderedStatus} rather than `detail().status` (`bzh:frontend-pending-override`).
 */
@Component({
  selector: 'app-chunk-detail-header',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    WorkRefLink,
    KitCloseButton,
    KitSwatch,
    ChunkActionsMenu,
    ChunkUrgency,
    RouterLink,
    AppLink,
    KitRef,
    KitDotJoin,
    KitJoinPart,
    MarkedName,
    MarkedNames,
  ],
  templateUrl: './chunk-detail-header.html',
  styleUrls: ['../drawer/drawer-header.css', './chunk-detail-header.css'],
})
export class ChunkDetailHeader {
  /** The chunk aggregate to render (identity, status, current node, pause, route). */
  readonly detail = input.required<ChunkHeaderDetail>();

  /** The chunk's project's color, drawn as the swatch beside its name; `null` draws the name alone. */
  readonly projectColor = input<string | null>(null);

  /** The chunk's status as the status chip renders it (`bzh:frontend-pending-override`).
   * Never consulted by the ⋮ menu's gates: those decide what the *next* click is
   * admissible to fire against the server-read status, which an in-flight mutation's own
   * predicted outcome must not perturb. */
  readonly renderedStatus = input.required<string>();

  /** The chunk detail route's path segments, before the chunk id — the longname link's target. */
  readonly linkBase = input<readonly string[]>(['/board', 'chunk']);

  /** The chunk-control port behind the ⋮ menu; `null` hides the menu. */
  readonly control = input<ChunkControl | null>(null);

  /** Run once the hub confirms a delete from the ⋮ menu. */
  readonly afterDelete = input<() => void>(() => undefined);

  /** Whether the header draws its close button — off where the screen has its own way back. */
  readonly closable = input(true);

  /** Whether the id wraps in full rather than clipping — for a header that has a screen's width and no more. */
  readonly wrapping = input(false, { transform: booleanAttribute });

  /** Emitted when the operator dismisses the dock. */
  readonly dismiss = output<void>();

  /** The chunk's work refs, for the header — each linked out to its source's web
   * address when the configured binding rendered one (a null `web_url` degrades to
   * plain text, no broken link). */
  protected readonly pointers = computed<ChunkHeaderDetail['work_refs']>(
    () => this.detail().work_refs ?? [],
  );

  /** The chunk's open operator pause, if any — who set it. Read off the
   * detail's `pause` fact, not `status`: a chunk both paused and parked on a question
   * derives `waiting_on_human`, so `status` alone would never surface it. */
  protected readonly pause = computed<ChunkHeaderDetail['pause']>(
    () => this.detail().pause ?? null,
  );

  /** The chunk's live route, if any — the runner fact reads off it. */
  protected readonly route = computed<ChunkHeaderDetail['route']>(
    () => this.detail().route ?? null,
  );

  /** Each runner's host name by runner id — a runner the map omits shows no host. */
  readonly runnerHosts = input<ReadonlyMap<string, string>>(new Map());

  /** The runner holding the route, as `host/runner`, or `null` while none does. */
  protected readonly claimantParts = computed<readonly NamePart[] | null>(() => {
    const route = this.route();
    return route
      ? runnerDisplayParts(
          route.runner_id,
          route.runner_name,
          this.runnerHosts().get(route.runner_id),
        )
      : null;
  });

  /** {@link claimantParts} in words — the ⋮ menu's `<runner>` slot. */
  protected readonly claimant = computed<string | null>(() => {
    const parts = this.claimantParts();
    return parts && namePartsText(parts);
  });

  /** The runner fact's tooltip — the display name the fact may clip, then the runner's full id. */
  protected readonly claimantTitle = computed<string | null>(() => {
    const route = this.route();
    return route
      ? runnerTitle(
          route.runner_id,
          route.runner_name,
          this.runnerHosts().get(route.runner_id),
        )
      : null;
  });

  /** The node the chunk currently sits at — `current_node_name`, then
   * `current_node_id`, then an em dash. */
  protected readonly currentNodeName = computed<string>(
    () =>
      this.detail().current_node_name ?? this.detail().current_node_id ?? '—',
  );
}
