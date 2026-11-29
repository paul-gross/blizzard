import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { LaneIcon, WORK_LINE_FAILURE, workLinesFailure } from 'fleet/chunk-card';
import { formatSeenTag } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  type KitCountCell,
  KitCountStrip,
  KitCountStripSkeleton,
  KitSkeleton,
} from 'fleet/kit';
import { AppLink } from 'fleet/shell';
import { cardStageColor, cardStageLabel, deliveredRecently, type DeliveryList, type DeliveryRow } from './delivery.model';

/** The phone list's two groups. */
type DeliveryFilter = 'delivering' | 'recent';

/**
 * The phone's Delivery list as compact cards — the chunks delivering above the chunks delivered in the board's done
 * window, under a strip of their counts that narrows the list to one. Presentational: the list, its read state and
 * the reading clock come in; a card links to the chunk's own delivery screen (`/delivery/chunk/:chunkId`).
 */
@Component({
  selector: 'app-delivery-glance-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitCountStrip, KitCountStripSkeleton, KitSkeleton, LaneIcon, AppLink, NgTemplateOutlet, RouterLink],
  templateUrl: './delivery-glance-view.html',
  styleUrl: './delivery-glance-view.css',
})
export class DeliveryGlanceView {
  readonly state = input.required<KitAsyncStateValue>();
  readonly list = input.required<DeliveryList>();
  readonly now = input.required<number>();

  protected readonly loadingDelivering = this.loadingRows(Math.floor(Math.random() * 3));
  protected readonly loadingRecent = this.loadingRows(1 + Math.floor(Math.random() * 6));

  private loadingRows(count: number): readonly number[] {
    return Array.from({ length: count }, () => 1 + Math.floor(Math.random() * 3));
  }

  protected titleSkeletonRows(chunkId: string): number {
    let hash = 0;
    for (const char of chunkId) hash = (hash * 31 + char.charCodeAt(0)) % 3;
    return 3 + hash;
  }

  /** The delivered rows delivered recently ({@link deliveredRecently}). */
  protected readonly recent = computed(() => deliveredRecently(this.list(), this.now()));

  /** The group the list is narrowed to, or `null` for both. A tile toggles, as the board glance's vitals do. */
  protected readonly filter = signal<DeliveryFilter | null>(null);

  /** The filter strip's two tiles: each group's count over its caption. */
  protected readonly filterCells = computed<readonly KitCountCell[]>(() => [
    { key: 'delivering', count: this.list().delivering.length, caption: 'delivering', testid: 'delivery-filter-delivering', selectable: true },
    { key: 'recent', count: this.recent().length, caption: 'delivered 48h', testid: 'delivery-filter-recent', selectable: true },
  ]);

  /** Takes a {@link filterCells} key, so always a {@link DeliveryFilter}. */
  protected toggle(key: string): void {
    const filter = key as DeliveryFilter;
    this.filter.update((current) => (current === filter ? null : filter));
  }

  protected readonly failureText = WORK_LINE_FAILURE;
  /** A card's failed lines' messages, for the whole-card link that covers them. */
  protected readonly failureTitle = workLinesFailure;
  protected readonly stageLabel = cardStageLabel;
  protected readonly stageColor = cardStageColor;

  protected age(row: DeliveryRow): string {
    return row.at ? formatSeenTag(row.at, this.now()) : '';
  }
}
