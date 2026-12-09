import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { asyncState } from 'fleet/core';
import { KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';

import { firstRowToOpen } from '../../core/first-row';
import { ProjectLens } from '../../core/project-lens';
import { injectHubCadencesQuery } from '../core/cadences.query';
import { type Cadence } from '../core/cadence.domain';
import { FleetCadenceList, type CadenceRowVm } from './cadence-list';
import { injectChildRecordKey, injectRecordsQualified } from '../core/garden-record.route';
import { parseRecordKey, recordCommands } from '../core/garden-record.domain';
import { cadenceRows, presentCadenceKey } from './gardening-cadences-page.model';
import { injectProjectMarkerOf } from '../core/project-marker';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/cadences` sub-tab — the project's cadences, beside a `<router-outlet>` holding whichever cadence the
 * URL names (`gardening-cadence-detail.ts`).
 *
 * A container: it injects the cadence query and forwards plain view models to the presentational
 * {@link FleetCadenceList}.
 */
@Component({
  selector: 'app-gardening-cadences-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetCadenceList, KitMasterDetail, KitPanel, RouterOutlet],
  templateUrl: './gardening-cadences-page.html',
  styleUrl: './gardening-cadences-page.css',
})
export class GardeningCadencesPage {
  private readonly lens = inject(ProjectLens);
  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  private readonly cadencesQuery = injectHubCadencesQuery();

  private readonly cadences = computed<readonly Cadence[]>(() => this.cadencesQuery.data() ?? []);

  /** Whether the board is on All, where a cadence is addressed by its project plus its slug. */
  private readonly qualified = injectRecordsQualified();

  /** The routed record's row key: its slug under a lens, its project plus slug on All (`route-state.ts`). */
  protected readonly routedKey = injectChildRecordKey('cadenceSlug');

  protected readonly selectedCadenceKey = computed<string | null>(() =>
    presentCadenceKey(this.routedKey(), this.cadences(), this.qualified()),
  );

  private readonly markerOf = injectProjectMarkerOf();

  protected readonly cadenceRows = computed<readonly CadenceRowVm[]>(() =>
    cadenceRows(this.cadences(), this.qualified(), this.markerOf()),
  );

  protected readonly cadencesState = computed<KitAsyncStateValue>(() =>
    asyncState(this.cadencesQuery, this.cadenceRows().length === 0),
  );

  protected selectCadence(key: string): void {
    void this.router.navigate(this.lens.link(this.commandsOf(key)), { queryParamsHandling: 'preserve' });
  }

  private commandsOf(key: string): readonly string[] {
    return recordCommands('cadences', parseRecordKey(key)!);
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'cadences']), { queryParamsHandling: 'preserve' });
  }

  constructor() {
    effect(() => {
      const settled = !this.cadencesQuery.isPending() && !this.cadencesQuery.isError();
      const keys = rowIds(this.cadenceRows(), 'key');
      const first = firstRowToOpen(this.routedKey(), keys, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(this.commandsOf(first)), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
