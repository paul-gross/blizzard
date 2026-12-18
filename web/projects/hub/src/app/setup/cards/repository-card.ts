import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { KitBadge, KitRef } from 'fleet/kit';

import { branchMarkerTone, lifecycleTone } from '../../core/lifecycle-tone';
import { RecordCard, TypedRecordCard } from './record-card';
import type { RepositoryCardVm } from './record-cards.model';

/** A repository as a linked card — its owner/repo, forge, and branch (its base branch, or a project link's effective branch marked inherited or override). Presentational. */
@Component({
  selector: 'app-repository-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, RecordCard, KitRef],
  templateUrl: './repository-card.html',
  styleUrl: './record-card-meta.css',
})
export class RepositoryCard extends TypedRecordCard {
  protected readonly retiredTone = lifecycleTone(true);
  protected readonly branchMarkerTone = branchMarkerTone;
  readonly card = input.required<RepositoryCardVm>();
  readonly checkNames = input<string>();
  /** The branch item's testid. */
  readonly branchTestid = input<string | null>(null);
}
