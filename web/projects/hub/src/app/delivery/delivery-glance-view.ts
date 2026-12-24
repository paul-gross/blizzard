import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { LaneIcon, WORK_LINE_FAILURE } from 'fleet/chunk-card';
import { formatSeenTag } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  type KitCountCell,
  KitCountStrip,
  KitCountStripSkeleton,
  KitRef,
  KitSkeleton,
} from 'fleet/kit';
import { AppLink } from 'fleet/shell';
import { cardStageColor, cardStageLabel, deliveryHoverTitle, type DeliveryList, type DeliveryRow } from './delivery.model';
import { GlanceCardSkeleton } from '../core/glance-card-skeleton/glance-card-skeleton';

/** The phone list's two groups. */
type DeliveryFilter = 'delivering' | 'delivered';

/**
 * The phone's Delivery list as compact cards — chunks with a repo still to land above the finished (landed, or ended
 * with a repo never landed), under a strip of their counts that narrows the list to one. Presentational: the list, its read state and the reading clock come in; a card
 * links to the chunk's own delivery screen (`/delivery/chunk/:chunkId`).
 */
@Component({
  selector: 'app-delivery-glance-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [GlanceCardSkeleton, KitAsyncState, KitCountStrip, KitCountStripSkeleton, KitSkeleton, LaneIcon, AppLink, NgTemplateOutlet, RouterLink, KitRef],
  templateUrl: './delivery-glance-view.html',
  styleUrl: './delivery-glance-view.css',
})
export class DeliveryGlanceView {
  readonly state = input.required<KitAsyncStateValue>();
  readonly list = input.required<DeliveryList>();
  readonly now = input.required<number>();

  protected readonly loadingDelivering = this.loadingRows(Math.floor(Math.random() * 3));
  protected readonly loadingDelivered = this.loadingRows(1 + Math.floor(Math.random() * 6));

  private loadingRows(count: number): readonly number[] {
    return Array.from({ length: count }, () => 1 + Math.floor(Math.random() * 3));
  }

  protected titleSkeletonRows(chunkId: string): number {
    let hash = 0;
    for (const char of chunkId) hash = (hash * 31 + char.charCodeAt(0)) % 3;
    return 3 + hash;
  }

  /** The group the list is narrowed to, or `null` for both. A tile toggles, as the board glance's vitals do. */
  protected readonly filter = signal<DeliveryFilter | null>(null);

  /** The filter strip's two tiles: each group's count over its caption. */
  protected readonly filterCells = computed<readonly KitCountCell[]>(() => [
    { key: 'delivering', count: this.list().delivering.length, caption: 'still to land', testid: 'delivery-filter-delivering', selectable: true },
    { key: 'delivered', count: this.list().delivered.length, caption: 'finished', testid: 'delivery-filter-delivered', selectable: true },
  ]);

  /** Takes a {@link filterCells} key, so always a {@link DeliveryFilter}. */
  protected toggle(key: string): void {
    const filter = key as DeliveryFilter;
    this.filter.update((current) => (current === filter ? null : filter));
  }

  protected readonly failureText = WORK_LINE_FAILURE;
  protected readonly hoverTitle = deliveryHoverTitle;
  protected readonly stageLabel = cardStageLabel;
  protected readonly stageColor = cardStageColor;

  protected age(row: DeliveryRow): string {
    return row.at ? formatSeenTag(row.at, this.now()) : '';
  }
}
