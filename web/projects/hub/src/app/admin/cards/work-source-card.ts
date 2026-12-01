import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitBadge } from 'fleet/kit';

import { builtInTone, lifecycleTone } from '../../core/lifecycle-tone';
import { RecordCard, TypedRecordCard } from './record-card';
import type { WorkSourceCardVm } from './record-cards.model';

/** A work source as a linked card — provider · locator, forge, and what the hub may do on it; the built-in hub source reads built-in, linked to every project. Presentational. */
@Component({
  selector: 'app-work-source-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, RecordCard],
  templateUrl: './work-source-card.html',
  styleUrl: './record-card-meta.css',
})
export class WorkSourceCard extends TypedRecordCard {
  protected readonly retiredTone = lifecycleTone(true);
  protected readonly builtInTone = builtInTone;
  readonly card = input.required<WorkSourceCardVm>();
}
