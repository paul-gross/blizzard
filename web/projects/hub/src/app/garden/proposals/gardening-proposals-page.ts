import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { acceptGardenProposalMutationKey, passGardenProposalMutationKey } from '../../core/mutation-keys';
import { asyncState, injectPendingMutationVariables } from 'fleet/core';
import { KitMasterDetail, type KitAsyncStateValue } from 'fleet/kit';
import { KitChips, type KitChipOption } from 'fleet/kit/chips';
import { KitSelect, type KitSelectOption } from 'fleet/kit/select';
import { ViewportService } from 'fleet/viewport';
import { FleetProposalList, type ProposalListRowVm } from './proposal-list';
import { type GardenProposalAcceptVars, type GardenProposalPassVars } from './garden-proposal.mutations';
import { injectHubGardenProposalsQuery } from './garden-proposals.query';
import { GardeningProposalsState } from './gardening-proposals-state';
import { injectHubRoutinesQuery } from '../core/routines.query';
import { type GardenRecordRef, parseRecordKey } from '../core/garden-record';
import { injectProjectFilter } from '../../core/project-filter';
import type { Proposal } from '../core/proposal.domain';
import {
  ALL_ROUTINES,
  SHOW_ALL,
  classChipValue,
  classParam,
  filterProposals,
  pendingClosureIds,
  proposalClassChips,
  proposalListRows,
  proposalRoute,
  proposalRoutineChips,
  proposalSelectionTarget,
  routineParam,
  showParam,
  waitingChipValue,
} from './gardening-proposals-page.model';

import { injectChildRouteParam, injectQueryFilters } from '../../core/route-state';
import { ProjectLens } from '../../core/project-lens';
import { injectProjectMarkerOf } from '../core/project-marker';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/proposals` sub-tab
 * (`blizzard-product:/delivered/garden/user-interface.md` §The docket) — the proposal
 * docket, filtered client-side by waiting state, by class, and by routine (`GET
 * /api/garden-proposals` declares no query parameters), beside a
 * `<router-outlet>` holding whichever proposal the URL names
 * (`gardening-proposal-detail.ts`).
 *
 * All three filters live in the query string (`route-state.ts`).
 *
 * A container: it injects the one list read and derives the rows the
 * presentational {@link FleetProposalList} renders. The class and routine chips
 * both come from the fetched data.
 *
 * On desktop, this is the one tab whose bare route does not rest on an empty pane:
 * {@link reconcileSelection} sends it to the first row of the *filtered* set. On
 * mobile the bare route is deliberately the docket screen, and a row pick drills
 * into its detail. Either way, the URL names exactly what the page is showing.
 */
@Component({
  selector: 'app-gardening-proposals-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetProposalList, KitMasterDetail, KitChips, KitSelect, RouterOutlet],
  templateUrl: './gardening-proposals-page.html',
  styleUrl: './gardening-proposals-page.css',
  providers: [GardeningProposalsState],
  host: {
    '[class.mobile]': 'mobile()',
    '[class.detail-open]': 'proposalId() !== null',
  },
})
export class GardeningProposalsPage {
  private readonly lens = inject(ProjectLens);
  private readonly state = inject(GardeningProposalsState);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);
  private readonly url = injectQueryFilters();
  private readonly proposalsQuery = injectHubGardenProposalsQuery();
  private readonly routinesQuery = injectHubRoutinesQuery();
  private readonly markerOf = injectProjectMarkerOf();
  /** The lens: on All, a routine chip carries its project, since two projects can share a slug. */
  private readonly projectFilter = injectProjectFilter();

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  private readonly proposals = computed<readonly Proposal[]>(() => this.proposalsQuery.data() ?? []);

  /** The `proposalId` the active detail child names (`route-state.ts`). */
  protected readonly proposalId = injectChildRouteParam('proposalId');

  private readonly waitingOnly = computed<boolean>(() => this.url.read('show') !== SHOW_ALL);

  /** Every proposal id a Pass or Accept mutation is currently pending for
   * (`bzh:frontend-pending-override`) — read by `mutationKey` alone; this container
   * owns neither mutation. Both are the domain's own two closing verbs
   * (`blizzard-context:/domain/findings-and-proposals.md` §Closing a proposal: pass or accept) and
   * closure is terminal — {@link isGardenProposalWaiting} reads `false` the instant
   * either lands, whichever closure kind it records, so this needs only the pending
   * id, never which of the two is in flight or what it mints. */
  private readonly pendingProposalPasses = injectPendingMutationVariables<GardenProposalPassVars>(
    passGardenProposalMutationKey,
  );
  private readonly pendingProposalAccepts = injectPendingMutationVariables<GardenProposalAcceptVars>(
    acceptGardenProposalMutationKey,
  );
  private readonly pendingProposalClosures = computed<ReadonlySet<string>>(() =>
    pendingClosureIds(this.pendingProposalPasses(), this.pendingProposalAccepts()),
  );

  /** `null` means every class — the docket's own "All classes" chip drops the param
   * rather than naming a magic class string, so a real class can never collide. */
  private readonly classFilter = computed<string | null>(() => this.url.read('class'));

  /** Every class present in the fetched data, alphabetized, each with an "All
   * classes" chip ahead of them — never a hardcoded vocabulary. */
  protected readonly classChips = computed<readonly KitChipOption[]>(() => proposalClassChips(this.proposals()));

  protected readonly classChipValue = computed<string>(() => classChipValue(this.classFilter()));

  protected onClassChoose(value: string): void {
    this.url.patch({ class: classParam(value) });
  }

  /** `All` renders first, matching the class row's own "All classes" lead, while
   * `Waiting` stays the resting selection — {@link waitingOnly} reads an absent
   * `show` param as waiting-only, so order here is presentation, not default. */
  protected readonly waitingChips: readonly KitChipOption[] = [
    { value: SHOW_ALL, label: 'All', testid: 'gardening-proposal-filter-all' },
    { value: 'waiting', label: 'Waiting', testid: 'gardening-proposal-filter-waiting' },
  ];

  /** `null` means every routine — mirrors {@link classFilter}'s "all drops the
   * param" shape. */
  private readonly routineFilter = computed<GardenRecordRef | null>(() => parseRecordKey(this.url.read('routine')));

  /** Every routine present in the fetched data, alphabetized, each with an "All
   * routines" chip ahead of them — never a hardcoded vocabulary, mirroring
   * {@link classChips}. A routine-less operator-authored proposal
   * contributes no chip of its own: `null` names no routine to filter by. */
  protected readonly routineChips = computed<readonly KitSelectOption[]>(() =>
    proposalRoutineChips(this.proposals(), this.routinesQuery.data(), this.projectFilter() === null, this.markerOf()),
  );

  protected readonly routineChipValue = computed<string>(() => this.url.read('routine') ?? ALL_ROUTINES);

  protected onRoutineChoose(value: string): void {
    this.url.patch({ routine: routineParam(value) });
  }

  protected readonly waitingChipValue = computed<string>(() => waitingChipValue(this.waitingOnly()));

  protected onWaitingChoose(value: string): void {
    this.url.patch({ show: showParam(value) });
  }

  /** The filtered set every other view model derives from; a proposal with a
   * pending Pass/Accept drops out of the waiting set (`bzh:frontend-pending-override`). */
  private readonly filteredProposals = computed<readonly Proposal[]>(() =>
    filterProposals(this.proposals(), {
      waitingOnly: this.waitingOnly(),
      cls: this.classFilter(),
      routine: this.routineFilter(),
      closing: this.pendingProposalClosures(),
    }),
  );

  protected readonly listRows = computed<readonly ProposalListRowVm[]>(() =>
    proposalListRows(this.filteredProposals(), this.markerOf()),
  );

  protected readonly listState = computed<KitAsyncStateValue>(() =>
    asyncState(this.proposalsQuery, this.listRows().length === 0),
  );

  protected select(proposalId: string): void {
    void this.router.navigate(this.lens.link(['/gardening', 'proposals', proposalId]), { queryParamsHandling: 'preserve' });
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'proposals']), { queryParamsHandling: 'preserve' });
  }

  constructor() {
    effect(() => this.reconcileSelection());
  }

  /**
   * Keeps the URL's proposal and the docket's filters agreeing, in both
   * directions. On desktop, a selection the current filters exclude — or a bare
   * route on a docket that has rows — resolves to the first filtered row. On
   * mobile, an excluded selection returns to the filtered docket and a bare route
   * remains there until the operator picks a row.
   *
   * Gated on the list read having settled — while it is pending
   * {@link filteredProposals} reads empty, and a bare "id not in rows" check would
   * bounce a deep link straight back before its own data ever arrived. On an error
   * the selection is left alone: a failed read is not evidence the proposal was
   * filtered out.
   *
   * A proposal an open closing dialog is for stays selected until that dialog closes.
   *
   * Converges in one step: the row it navigates to is by construction in the
   * filtered set, so the next pass stays. `replaceUrl: true`
   * so a filter change never pushes a history entry the operator has to click back
   * through, and the filters ride along — they are why the navigation happened.
   */
  private reconcileSelection(): void {
    const target = proposalSelectionTarget(
      !this.proposalsQuery.isPending() && !this.proposalsQuery.isError(),
      this.proposalId(),
      rowIds(this.filteredProposals(), 'id'),
      this.mobile(),
      this.state.dialogProposalId(),
    );
    if (target === null) return;
    void this.router.navigate(
      this.lens.link(proposalRoute(target.proposalId)),
      { replaceUrl: true, queryParamsHandling: 'preserve' },
    );
  }
}
