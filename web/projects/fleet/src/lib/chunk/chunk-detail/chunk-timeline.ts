import { ChangeDetectionStrategy, Component, computed, inject, input, output } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { RouterLink } from '@angular/router';

import type { TimelineDetail } from './chunk-timeline-rows';
import { FLEET_MARKS } from '../../core/marks/fleet-marks';
import { openWord } from '../../core/open-vocabulary.domain';
import { MarkedName } from '../../core/marks/marked-name';
import { MarkedNames } from '../../core/marks/marked-names';
import { type NamePart, namePartsText } from '../../core/marks/name-part';
import { injectRunnerHostNames, injectRunnerNames, runnerBoardNameParts } from '../../core/runner-display-name';
import { SessionEfficiency } from '../../core/session-efficiency-view';
import { formatCost } from '../../core/cost-format';
import { injectNowSignal } from '../../core/now-signal/now-signal';
import { KitAsyncState } from '../../kit/kit-async-state';
import { KitSectionHead } from '../../kit/kit-section-head';
import {
  deriveActiveRow,
  deriveHistoryRows,
  type HistoryRow,
  type StepUsageTotal,
  rowChoice,
  rowMark,
  usageForStep as sumStepUsage,
} from './chunk-timeline-rows';
import { chunkGraphLabel } from './graph-label';
import { AppLink } from '../../core/app-scope';
import { toneColor } from '../../kit/kit-badge';
import { KitLink } from '../../kit/kit-link';
import { verdictTone } from './verdict-tone';
import { deriveActiveGraphHeader, deriveGraphHeaders } from './chunk-timeline-graphs.model';
import { activatedKey, ranBy, rowSpan, rowTestid } from './chunk-timeline.model';

/** The chunk's node-history timeline — one row per judged node,
 * oldest-first: the node, the verdict that closed it in an aligned column
 * (`BUILD  PASS`, `REVIEW  FAIL`), and where that verdict routed the chunk —
 * capped by a synthetic row for the node currently in flight (`RUN` in cyan,
 * or the parked state's own verb), plus each step's own summed usage.
 * Row derivation ({@link HistoryRow}, {@link ActiveRow}, usage
 * summing) lives in `chunk-timeline-rows.ts` (`canon:one-owner`) — this
 * component only renders it. Presentational either way a row responds:
 * {@link activatable} makes a keyed row emit {@link ChunkTimeline.pickStep}
 (for a host already on the right route); the default,
 * non-activatable mode instead links a keyed row to the chunk detail page's
 * Node history tab under {@link linkBase} via a plain `routerLink`, with no
 * injected `Router`.
 *
 * Each `<li>` stays a bare grid item — its own listitem role is what lets a
 * screen reader announce `.timeline` as an `<ol>` with the right item count.
 * The row inside it is one interactive element: an `<a>` to the chunk page's step, a `<button>` that picks it when
  * {@link activatable}, or a plain `<div>` for a keyless row. Graph links occupy separate header rows,
  * so no anchor nests another, and the whole node row takes the native cursor, URL preview and tooltips. `.step`
 * subgrids a second time from the bare `<li>`'s own subgrid, so the verdict column stays aligned across the nesting.
 */
@Component({
  selector: 'fleet-chunk-detail-timeline',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitSectionHead, NgTemplateOutlet, SessionEfficiency, RouterLink, AppLink, KitLink, MarkedName, MarkedNames],
  templateUrl: './chunk-timeline.html',
  styleUrl: './chunk-timeline.css',
})
export class ChunkTimeline {
  /** The chunk aggregate to render (its recorded history, current node, and usage). */
  readonly detail = input.required<TimelineDetail>();

  /** Whether to render this component's own "Node history" heading, which
   * also serves as an `aria-labelledby` target. Set `false` when the host
   * already titles the section. */
  readonly heading = input(true);

  /** Show only the dollar amount in each step's usage line. */
  readonly costOnly = input(false);

  /** Whether a row carrying a real join key activates by mouse/Enter/Space, emitting
   * {@link pickStep}, instead of linking to the chunk detail page's Node history tab
   * under {@link linkBase}. Either way, a keyed row draws the hover wash and takes the
   * focus/keyboard affordance — a keyless row (a migration, bounce, or restart, or an active row with no
   * epoch yet) draws neither, regardless of this input. `false` (the default) links;
   * a host already on the route a link would point at sets this `true`. */
  readonly activatable = input(false);

  /** The currently selected row's own key, or `null` — visual only, drawn from the
   * URL by the consumer that owns selection; this component injects no router. */
  readonly selectedKey = input<string | null>(null);

  /** The chunk detail route's own path segments, before the chunk id — the base of the link a non-activatable
   * keyed row builds to reach that node on the full chunk detail page. Unused while
   * {@link activatable} is `true`, since an activatable row emits instead of linking. */
  readonly linkBase = input<readonly string[]>(['/board', 'chunk']);

  /** The graphs view's path segments for the heading and consecutive graph-run headers; `null` leaves them plain text. */
  readonly graphLinkBase = input<readonly string[] | null>(null);

  /** The chunk's graph as `G-XXXX#name-YYYYMMDD`, beside the heading. */
  protected readonly graphLabel = computed(() => chunkGraphLabel(this.detail()));

  /** Emitted with an activated row's join key, or `null` when the already-selected
   * row is re-activated — the only way to clear a step selection from this component,
   * since re-navigating to an identical URL is a no-op the router drops.
   * Never emitted for a `null`-keyed row (a migration, bounce, or restart, or an active
   * row with no epoch yet) or while {@link activatable} is `false`. */
  readonly pickStep = output<string | null>();

  protected readonly rowMark = rowMark;
  protected readonly rowChoice = rowChoice;
  protected readonly verdictTone = verdictTone;
  protected readonly toneColor = toneColor;
  protected readonly formatCost = formatCost;

  protected readonly chunkId = computed(() => this.detail().chunk_id);

  protected rowTestid(row: HistoryRow): string {
    return rowTestid(row);
  }

  protected onActivate(key: string | null): void {
    if (!this.activatable() || key === null) return;
    this.pickStep.emit(activatedKey(key, this.selectedKey()));
  }


  protected readonly historyRows = computed<readonly HistoryRow[]>(() => deriveHistoryRows(this.detail(), new Date(this.now())));

  /** The tick `historyRows` stamps read against, so "HH:MM" rolls over to "Yesterday". */
  private readonly now = injectNowSignal();

  protected readonly graphHeaders = computed(() => deriveGraphHeaders(this.historyRows()));

  private readonly marks = inject(FLEET_MARKS);
  protected readonly markedStop = computed(() => {
    const detail = this.detail();
    return (detail.stopped_at || openWord(detail.status) === 'stopped') && this.marks().stopped.has(detail.graph_id);
  });
  protected readonly markedCompletion = computed(() => {
    const detail = this.detail();
    return detail.operator_completed_at && this.marks().done.has(detail.graph_id);
  });
  protected readonly activeGraphHeader = computed(() => deriveActiveGraphHeader(this.historyRows(), this.detail()));

  /** The node currently in flight, as a synthetic timeline row — `RUN` while a worker
   * drives it, or the parked state's own verb (`WAITING`, `NEEDS HUMAN`, `PAUSED`).
   * Null before the chunk starts (`not_ready`/`ready`) and after it ends
   * (`done`/`stopped`): those states have no node mid-flight to report. */
  protected readonly activeRow = computed(() => deriveActiveRow(this.detail()));

  /** The grid rows the stamp cell spans. */
  protected rowSpan(row: HistoryRow): number {
    return rowSpan(!!this.usageForStep(row), row.bounce?.identity);
  }

  private readonly runnerHosts = injectRunnerHostNames();
  private readonly runnerNames = injectRunnerNames();

  protected readonly text = namePartsText;

  /** The step's "ran by" line, its runner named as {@link runnerBoardNameParts} names it. */
  protected ranBy(u: StepUsageTotal): readonly NamePart[] | null {
    return ranBy(u, (runnerId) => runnerBoardNameParts(runnerId, this.runnerNames().get(runnerId), this.runnerHosts().get(runnerId)));
  }

  /** One history row's summed usage, or `null` when no usage fact has landed for its
   * `(nodeId, epoch)` yet — matches the row's origin node against every usage entry
   * recorded there. Multiple invocations at one step (spawn/resume/judge) fold into
   * one figure so the timeline reads one lap's cost per line. */
  protected usageForStep(row: HistoryRow) {
    return sumStepUsage(this.detail(), row);
  }
}
