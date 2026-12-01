import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitBadge } from 'fleet/kit';

import { lifecycleTone } from '../../core/lifecycle-tone';
import { RecordCard, TypedRecordCard } from './record-card';
import type { ForgeCardVm } from './record-cards.model';

/** A forge as a linked card — its kind and host. Presentational. */
@Component({
  selector: 'app-forge-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, RecordCard],
  templateUrl: './forge-card.html',
  styleUrl: './record-card-meta.css',
})
export class ForgeCard extends TypedRecordCard {
  protected readonly retiredTone = lifecycleTone(true);
  readonly card = input.required<ForgeCardVm>();
}
