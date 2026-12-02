import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitBadge } from 'fleet/kit';

import { lifecycleTone } from '../../core/lifecycle-tone';
import { RecordCard, TypedRecordCard } from './record-card';
import type { CredentialCardVm } from './record-cards.model';

/** A credential as a linked card — its binding and forge. Presentational. */
@Component({
  selector: 'app-credential-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, RecordCard],
  templateUrl: './credential-card.html',
  styleUrl: './record-card-meta.css',
})
export class CredentialCard extends TypedRecordCard {
  protected readonly retiredTone = lifecycleTone(true);
  readonly card = input.required<CredentialCardVm>();
}
