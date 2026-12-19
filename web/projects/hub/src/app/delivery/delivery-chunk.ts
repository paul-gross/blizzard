import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';

import { foldTitles, WORK_LINE_FAILURE } from 'fleet/chunk-card';
import { KitRef, KitSkeleton } from 'fleet/kit';
import type { DeliveryChunkRef } from './delivery.model';

/**
 * A chunk as a Delivery row names it — each work item's ref over its title, as the board's list rows do, a long group
 * folded behind a disclosure. A chunk with no work refs names its short id alone.
 */
@Component({
  selector: 'app-delivery-chunk',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitSkeleton, KitRef],
  templateUrl: './delivery-chunk.html',
  styleUrl: './delivery-chunk.css',
})
export class DeliveryChunk {
  readonly ref = input.required<DeliveryChunkRef>();

  protected readonly failureText = WORK_LINE_FAILURE;
  protected readonly expanded = signal(false);

  /** The items shown, and how many the fold hides. */
  protected readonly fold = computed(() => foldTitles(this.ref().lines, this.expanded()));

  protected toggleFold(): void {
    this.expanded.update((open) => !open);
  }
}
