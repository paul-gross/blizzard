import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { asyncState } from 'fleet/core';
import { KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';

import { firstRowToOpen } from '../../core/first-row';
import { ProjectLens } from '../../core/project-lens';
import { injectChildRouteParam } from '../../core/route-state';
import { injectHubCadencesQuery } from '../core/cadences.query';
import { type Cadence } from '../core/cadence.domain';
import { FleetCadenceList, type CadenceRowVm } from './cadence-list';
import { cadenceRows, presentCadenceSlug } from './gardening-cadences-page.model';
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

  protected readonly cadenceSlugParam = injectChildRouteParam('cadenceSlug');

  protected readonly selectedCadenceSlug = computed<string | null>(() =>
    presentCadenceSlug(this.cadenceSlugParam(), this.cadences()),
  );

  protected readonly cadenceRows = computed<readonly CadenceRowVm[]>(() => cadenceRows(this.cadences()));

  protected readonly cadencesState = computed<KitAsyncStateValue>(() =>
    asyncState(this.cadencesQuery, this.cadenceRows().length === 0),
  );

  protected selectCadence(slug: string): void {
    void this.router.navigate(this.lens.link(['/gardening', 'cadences', slug]), { queryParamsHandling: 'preserve' });
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'cadences']), { queryParamsHandling: 'preserve' });
  }

  constructor() {
    effect(() => {
      const settled = !this.cadencesQuery.isPending() && !this.cadencesQuery.isError();
      const slugs = rowIds(this.cadenceRows(), 'slug');
      const first = firstRowToOpen(this.cadenceSlugParam(), slugs, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(['/gardening', 'cadences', first]), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
