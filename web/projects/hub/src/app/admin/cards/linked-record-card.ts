import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { CredentialCard } from './credential-card';
import { ForgeCard } from './forge-card';
import { RecordCard, TypedRecordCard } from './record-card';
import type { RecordCardVm } from './record-cards.model';
import { RepositoryCard } from './repository-card';
import { SecretCard } from './secret-card';
import { WorkSourceCard } from './work-source-card';

/** Any linked record as its type's card — the one place a card VM's `type` picks the card. Presentational. */
@Component({
  selector: 'app-linked-record-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CredentialCard, ForgeCard, RecordCard, RepositoryCard, SecretCard, WorkSourceCard],
  templateUrl: './linked-record-card.html',
  styleUrl: './linked-record-card.css',
})
export class LinkedRecordCard extends TypedRecordCard {
  readonly card = input.required<RecordCardVm>();
}
