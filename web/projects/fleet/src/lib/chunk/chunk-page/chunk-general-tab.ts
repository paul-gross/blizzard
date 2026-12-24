import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { RouterLink } from '@angular/router';

import type { ChunkDetail } from './chunk-detail.model';
import { type AwaitingHumanFormActions } from '../awaiting-human/awaiting-human.domain';
import { ChunkAwaitingHuman } from '../awaiting-human/chunk-awaiting-human';
import { ChunkFacts } from '../chunk-detail/chunk-facts';
import { ChunkIssuePane } from '../chunk-detail/chunk-issue-pane';
import { ChunkTimeline } from '../chunk-detail/chunk-timeline';
import { chunkGraphLabel } from '../chunk-detail/graph-label';
import { type WorkItemsState } from '../chunk-detail/work-items-state';
import { MarkedName } from '../../core/marks/marked-name';
import { KitPanel, KitPanelHeader } from '../../kit/kit-panel';
import { KitLink } from '../../kit/kit-link';
import { KitPanelStack } from '../../kit/kit-panel-stack';
import { ChunkDelivery } from '../chunk-detail/chunk-delivery';
import { ChunkEscalation } from '../chunk-detail/chunk-escalation';
import { hasDelivery } from '../chunk-detail/has-delivery';
import { AppLink } from '../../core/app-scope';

/**
 * The chunk detail page's General tab.
 *
 * Every section is a `fleet` presentational component (`bzh:frontend-kit`) —
 * {@link ChunkFacts},
 * {@link ChunkIssuePane}, {@link ChunkTimeline},
 * {@link ChunkAwaitingHuman} — this component only picks the arrangement: a
 * two-column grid at ≥720px — open asks, work item, issues, answered questions
 * and decisions in the left column, node history beside them. On mobile node
 * history precedes the answered trail and decisions.
 *
 * Presentational only, `bzh:frontend-container-presentational`: inputs in,
 * {@link pickStep} back out, no injection. {@link canAnswer}, {@link canResolve}, and
 * {@link graphLinkBase} default to read-only (off, unlinked), so a caller with no
 * actions opts into nothing; {@link issuePanePlacement} defaults to
 * {@link ChunkIssuePane}'s own `'center'`.
 */
@Component({
  selector: 'fleet-chunk-general-tab',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ChunkAwaitingHuman, ChunkEscalation, ChunkFacts, ChunkIssuePane, ChunkTimeline, ChunkDelivery, KitPanel, KitPanelHeader, KitPanelStack, NgTemplateOutlet, RouterLink, AppLink, KitLink, MarkedName],
  templateUrl: './chunk-general-tab.html',
  styleUrl: './chunk-general-tab.css',
})
export class ChunkGeneralTab {
  /** The chunk aggregate to render. */
  readonly detail = input.required<ChunkDetail>();

  /** The chunk's related work-source items + fetch state. */
  readonly workItems = input<WorkItemsState>({ status: 'loading', items: [] });

  /** Whether the current identity may answer an open question (`question:answer`),
   * forwarded to {@link ChunkAwaitingHuman}. */
  readonly canAnswer = input(false);

  /** Whether the current identity may resolve an open gate decision (`gate:resolve`),
   * forwarded to {@link ChunkAwaitingHuman}. */
  readonly canResolve = input(false);

  /** How the awaiting-human forms save, forwarded to {@link ChunkAwaitingHuman}; `null`
   * (the default) renders them read-only. */
  readonly awaitingHumanActions = input<AwaitingHumanFormActions | null>(null);

  /** The graphs view's own path segments, the node history panel's graph label links to — `null` (the default)
   * withholds the link. */
  readonly graphLinkBase = input<readonly string[] | null>(null);

  /** The chunk page's own path segments, before the chunk id — each dependency neighbor links there. */
  readonly chunkLinkBase = input<readonly string[]>(['/board', 'chunk']);

  /** What the chunk waits on a human for, read once for every awaiting-human section. */
  protected readonly awaitingHuman = computed(() => this.detail().awaitingHuman);

  /** The chunk's graph as `G-XXXX#name-YYYYMMDD`, beside the node history label. */
  protected readonly graphLabel = computed(() => chunkGraphLabel(this.detail()));

  /** The events view's own path segments, before the `?chunk=` filter — set, the tab
   * links this chunk's own events beside its node history; `null` (the default)
   * withholds the link, since only a daemon serving an events feed has one to reach. */
  readonly eventsLinkBase = input<readonly string[] | null>(null);

  /** The issue pane's placement — `'center'` (the default) or `'inline'` for a
   * narrow host. */
  readonly issuePanePlacement = input<'center' | 'inline'>('center');

  /** Whether General includes its node-history summary. Defaults to `true`; a caller
   * with its own dedicated node-history surface opts out. */
  readonly showNodeHistory = input(true);

  /** Emitted with a node's join key when the operator activates it in this tab's own
   * node-history summary — {@link ChunkTimeline.pickStep} forwarded straight through, a
   * pure activation signal this tab holds no selection state of its own for. */
  readonly pickStep = output<string | null>();

  /** Whether the delivery section shows — {@link hasDelivery}. */
  protected readonly showDelivery = computed(() => hasDelivery(this.detail()));

  protected readonly pointerCount = computed(() => this.detail().work_refs?.length ?? 0);

}
