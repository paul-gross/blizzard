import { ChangeDetectionStrategy, Component, computed, input, output, signal } from '@angular/core';

import { shortCommitHash } from '../../core/commit-hash';
import { MarkedNames } from '../../core/marks/marked-names';
import { MarkedRunner } from '../../core/marks/marked-runner';
import { namePartsText } from '../../core/marks/name-part';
import { FleetWhen } from '../../core/when-display/fleet-when';
import { KitBadge, toneColor } from '../../kit/kit-badge';
import { KitCardOpen } from '../../kit/kit-card-open';
import { KitSkeleton } from '../../kit/kit-skeleton';
import { projectTint } from '../../kit/kit-swatch-color';
import { KitRef } from '../../kit/kit-ref';
import { KitLink } from '../../kit/kit-link';
import { ChunkBlocked } from './chunk-blocked';
import { type ChunkCardView, foldTitles, landingCountLabel, WORK_LINE_FAILURE, workLinesFailure } from './chunk-card.model';

/**
 * One chunk as a row of a board's list view, read across the full width: its id over its work items and, once
 * finished, when it finished; the runner holding it over its step and delivery; then its cost, or else the status
 * its row names, in the status tone.
 *
 * The row lays its cells on its container's `--list-columns` tracks, so each board sets its own columns. The left
 * edge and the closing line are drawn in the status tone (`toneColor`, through one bound `--edge` property).
 * What only one app draws enters through named slots: a lead ahead of the work (`[chunkRowLead]`), the closing
 * line's icon (`[chunkRowFinishedIcon]`), and a live worker's line under the step (`[chunkRowWorker]`),
 * and a progress mark just above the step (`[chunkRowProgress]`).
 *
 * Presentational only: activation leaves as {@link selectChunk}, exactly as a card's does.
 */
@Component({
  selector: 'fleet-chunk-list-row',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ChunkBlocked, FleetWhen, KitBadge, KitCardOpen, KitSkeleton, KitRef, KitLink, MarkedNames, MarkedRunner],
  templateUrl: './chunk-list-row.html',
  styleUrl: './chunk-list-row.css',
})
export class ChunkListRow {
  protected readonly shortCommitHash = shortCommitHash;
  protected readonly toneColor = toneColor;
  protected readonly landingLabel = landingCountLabel;
  protected readonly failureText = WORK_LINE_FAILURE;

  readonly card = input.required<ChunkCardView>();
  readonly selected = input(false);
  readonly gated = input(false);

  /** Emitted with the chunk id when the row is activated. */
  readonly selectChunk = output<string>();

  protected readonly expanded = signal(false);

  protected readonly projectTint = computed(() => projectTint(this.card().projectColor));

  /** The items the row shows — each a work-ref label over its title — and how many its fold hides. */
  protected readonly fold = computed(() => foldTitles(this.card().workLines, this.expanded()));

  /** The row's hover text while a shown line has failed ({@link workLinesFailure}). */
  protected readonly failureTitle = computed(() => workLinesFailure(this.fold().shown));

  /** The status tone as a colour — the row's left edge and closing line. */
  protected readonly edge = computed(() => toneColor(this.card().tone));

  /** The step's hover text — its own, else the line in words. */
  protected readonly stepTitle = computed(() => this.card().stepTitle ?? namePartsText(this.card().step));

  protected toggleFold(): void {
    this.expanded.update((open) => !open);
  }
}
