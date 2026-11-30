import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { FleetRunList } from './run-list';
import { KitMasterDetail, KitPanel } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';

import { injectChildRouteParam } from '../../core/route-state';
import { GardeningRunsState } from './gardening-runs-state';
import { ProjectLens } from '../../core/project-lens';
import { injectLensedProject } from '../../core/lensed-project';
import { firstRowToOpen } from '../../core/first-row';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/runs` sub-tab — the run list, beside a `<router-outlet>` holding
 * whichever run's delta the URL names (`gardening-run-detail.ts`). The run list
 * and a run's own delta are unrelated concepts and get one tab each.
 *
 * `gardening-scopes-page.ts`'s own parent-list/child-detail shape, for the same
 * reason: nesting the detail under the list is what keeps this component — and the
 * list's scroll position — alive across a row pick. This tab also provides the
 * {@link GardeningRunsState} the two halves share, since the list read's own
 * reporting window cannot be re-derived independently on the other side of the
 * route boundary.
 *
 * A container: the run rows come off that shared read and go to the presentational
 * {@link FleetRunList}, which injects no query of its own.
 */
@Component({
  selector: 'app-gardening-runs-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetRunList, KitMasterDetail, KitPanel, RouterOutlet],
  templateUrl: './gardening-runs-page.html',
  styleUrl: './gardening-runs-page.css',
  providers: [GardeningRunsState],
})
export class GardeningRunsPage {
  private readonly lens = inject(ProjectLens);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  protected readonly runs = inject(GardeningRunsState);

  private readonly project = injectLensedProject();

  /** The project every row listed here belongs to: its name once read, its slug until then. */
  protected readonly projectName = computed(() => this.project()?.name ?? this.lens.slug() ?? '');

  /** The `chunkId` the active detail child names (`route-state.ts`). */
  protected readonly chunkId = injectChildRouteParam('chunkId');

  protected selectRun(chunkId: string): void {
    void this.router.navigate(this.lens.link(['/gardening', 'runs', chunkId]), { queryParamsHandling: 'preserve' });
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'runs']), { queryParamsHandling: 'preserve' });
  }

  constructor() {
    effect(() => {
      const query = this.runs.runsQuery;
      const settled = !query.isPending() && !query.isError();
      const ids = rowIds(this.runs.listRows(), 'chunkId');
      const first = firstRowToOpen(this.chunkId(), ids, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(['/gardening', 'runs', first]), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
