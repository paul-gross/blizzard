import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { openWord } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitBadge } from 'fleet/kit';
import type { RepositoryCheck } from './repository.domain';

@Component({
  selector: 'app-repository-checks',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitBadge],
  templateUrl: './repository-checks.html',
  styleUrl: './repository-checks.css',
})
export class RepositoryChecks {
  readonly rows = input.required<readonly RepositoryCheck[]>();
  readonly state = input.required<KitAsyncStateValue>();
  protected readonly openWord = openWord;
}
