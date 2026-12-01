import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitBadge } from 'fleet/kit';

import { lifecycleTone } from '../../core/lifecycle-tone';
import { RecordCard, TypedRecordCard } from './record-card';
import type { SecretCardVm } from './record-cards.model';

/** A secret as a linked card — how many records reference it; never its value. Presentational. */
@Component({
  selector: 'app-secret-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, RecordCard],
  templateUrl: './secret-card.html',
  styleUrl: './record-card-meta.css',
})
export class SecretCard extends TypedRecordCard {
  protected readonly retiredTone = lifecycleTone(true);
  readonly card = input.required<SecretCardVm>();
}
