import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { asyncState } from 'fleet/core';
import { KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';
import { FleetRoutineList, type RoutineListRowVm } from './routine-list';
import type { GraphSummary } from '../../graphs/graph.domain';
import { injectHubGraphsQuery } from '../../graphs/graphs.query';
import type { Routine } from '../core/routine.domain';
import { injectHubRoutinesQuery } from '../core/routines.query';

import { injectProjectMarkerOf } from '../core/project-marker';
import { injectChildRecordKey, injectRecordsQualified } from '../core/garden-record.route';
import { parseRecordKey, recordCommands } from '../core/garden-record.domain';
import { presentRoutineKey, routineListRows } from './gardening-routines-page.model';
import { ProjectLens } from '../../core/project-lens';
import { firstRowToOpen } from '../../core/first-row';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/routines` sub-tab (`blizzard-product:/delivered/garden/user-interface.md` §Declaring
 * and running a routine) — the routine list, beside a `<router-outlet>` holding
 * whichever routine the URL names (`gardening-routine-detail.ts`).
 *
 * `gardening-scopes-page.ts`'s own parent-list/child-detail shape, for the same
 * reason: nesting the detail under the list is what keeps this component — and
 * the list's scroll position — alive across a row pick.
 *
 * A container: it injects the routine and graph queries and forwards plain view
 * models to the presentational {@link FleetRoutineList}, which injects no query of
 * its own. `blocked` is resolved per row off the same effective-graph lookup
 * a run itself refuses on (`gardening-effective-graph.ts`), shared with the detail
 * pane that resolves it for the selected routine.
 */
@Component({
  selector: 'app-gardening-routines-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetRoutineList, KitMasterDetail, KitPanel, RouterOutlet],
  templateUrl: './gardening-routines-page.html',
  styleUrl: './gardening-routines-page.css',
})
export class GardeningRoutinesPage {
  private readonly lens = inject(ProjectLens);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  private readonly routinesQuery = injectHubRoutinesQuery();
  private readonly graphsQuery = injectHubGraphsQuery();

  private readonly routines = computed<readonly Routine[]>(() => this.routinesQuery.data() ?? []);
  private readonly graphs = computed<readonly GraphSummary[]>(() => this.graphsQuery.data() ?? []);

  /** Whether the board is on All, where a routine is addressed by its project plus its slug. */
  private readonly qualified = injectRecordsQualified();

  /** The routed record's row key: its slug under a lens, its project plus slug on All (`route-state.ts`). */
  protected readonly routedKey = injectChildRecordKey('routineSlug');

  /** The effective selection: the routed routine if it still names a routine the
   * loaded data actually has, else `null` — never a stale highlight left over from
   * a routine that no longer exists. */
  protected readonly selectedRoutineKey = computed<string | null>(() =>
    presentRoutineKey(this.routedKey(), this.routines(), this.qualified()),
  );

  protected selectRoutine(key: string): void {
    void this.router.navigate(this.lens.link(this.commandsOf(key)), { queryParamsHandling: 'preserve' });
  }

  private commandsOf(key: string): readonly string[] {
    return recordCommands('routines', parseRecordKey(key)!);
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'routines']), { queryParamsHandling: 'preserve' });
  }

  private readonly markerOf = injectProjectMarkerOf();

  protected readonly listRows = computed<readonly RoutineListRowVm[]>(() =>
    routineListRows(this.routines(), this.graphs(), this.graphsQuery, this.qualified(), this.markerOf()),
  );

  protected readonly listState = computed<KitAsyncStateValue>(() =>
    asyncState(this.routinesQuery, this.routines().length === 0),
  );

  constructor() {
    effect(() => {
      const settled = !this.routinesQuery.isPending() && !this.routinesQuery.isError();
      const keys = rowIds(this.listRows(), 'key');
      const first = firstRowToOpen(this.routedKey(), keys, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(this.commandsOf(first)), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
