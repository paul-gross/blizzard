import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { compactRef, FleetWhen } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitPanel, KitSwatch } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';
import type { ProjectMarker } from '../core/project-marker';

/** One row of the proposal docket list — just enough to pick a proposal (`hub
 * garden-proposal list` is the read this list serves). `waiting` is the row's own
 * copy of `isGardenProposalWaiting`, so the list never re-derives it from a closure
 * it doesn't carry. */
export interface ProposalListRowVm {
  readonly proposalId: string;
  readonly title: string;
  readonly proposalClass: string;
  readonly waiting: boolean;
  readonly createdAt: string;
  /** The row's project, marked on All with several projects; absent otherwise. */
  readonly project?: ProjectMarker | null;
}

/**
 * The garden proposal docket's list — presentational only, no query injection.
 * Renders the rows it is handed (already filtered by the container's waiting/class
 * state), highlights `selectedId`, and emits `proposalPick` on a row click; the
 * container owns what "selected" then does. `FleetRoutineList`'s own shape.
 */
@Component({
  selector: 'app-proposal-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetWhen, KitAsyncState, KitPanel, KitSelectList, KitSelectRow, KitSwatch],
  templateUrl: './proposal-list.html',
  styleUrl: './proposal-list.css',
})
export class FleetProposalList {
  readonly rows = input.required<readonly ProposalListRowVm[]>();
  readonly selectedId = input<string | null>(null);
  readonly state = input.required<KitAsyncStateValue>();

  /** Named `proposalPick`, not `select` — `@angular-eslint/no-output-native` forbids
   * an output shadowing the native DOM `select` event. */
  readonly proposalPick = output<string>();

  protected readonly compactRef = compactRef;

  protected pick(proposalId: string): void {
    this.proposalPick.emit(proposalId);
  }
}
