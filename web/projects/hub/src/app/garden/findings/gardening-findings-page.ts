import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { asyncState } from 'fleet/core';
import { KitButton, KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { KitSelect } from 'fleet/kit/select';
import { ViewportService } from 'fleet/viewport';
import { FleetFindingList, type FindingListRowVm } from '../core/finding-list';

import { injectChildRouteParam } from '../../core/route-state';
import { injectFindingsBucketFilters } from './gardening-findings-bucket-filters';
import { findingListRows } from './gardening-findings-page.model';
import { ProjectLens } from '../../core/project-lens';
import { firstRowToOpen } from '../../core/first-row';
import { injectProjectMarkerOf } from '../core/project-marker';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/findings` sub-tab — the findings triage list and its filter row,
 * beside a `<router-outlet>` holding whichever finding the URL names
 * (`gardening-finding-detail.ts`, where triage itself lives).
 *
 * A container: it injects the bucket read through
 * `gardening-findings-bucket-filters.ts`, which owns the filters, and forwards
 * plain rows to the presentational {@link FleetFindingList}. The four filters
 * render as `fleet-kit-select` dropdowns, each with a leading "All" option.
 */
@Component({
  selector: 'app-gardening-findings-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetFindingList, KitButton, KitMasterDetail, KitPanel, KitSelect, RouterOutlet],
  templateUrl: './gardening-findings-page.html',
  styleUrl: './gardening-findings-page.css',
  host: {
    '[class.mobile]': 'mobile()',
    '[class.detail-open]': 'findingId() !== null',
  },
})
export class GardeningFindingsPage {
  private readonly lens = inject(ProjectLens);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  protected readonly filters = injectFindingsBucketFilters();

  /** The `findingId` the active detail child names (`route-state.ts`). */
  protected readonly findingId = injectChildRouteParam('findingId');

  private readonly markerOf = injectProjectMarkerOf();

  /** The bucket's rows, naming only the routine/scope dimension the active
   * filter leaves unnamed. */
  protected readonly findingListRows = computed<readonly FindingListRowVm[]>(() =>
    findingListRows(
      this.filters.filteredBucket(),
      this.filters.selectedRoutine(),
      this.filters.selectedScope(),
      this.filters.routines(),
      this.markerOf(),
    ),
  );

  protected readonly bucketState = computed<KitAsyncStateValue>(() =>
    asyncState(this.filters.bucketQuery, this.findingListRows().length === 0),
  );

  protected selectFinding(findingId: string): void {
    void this.router.navigate(this.lens.link(['/gardening', 'findings', findingId]), { queryParamsHandling: 'preserve' });
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'findings']), { queryParamsHandling: 'preserve' });
  }

  /**
   * On desktop the bare route opens the first loaded row. A named finding stays
   * selected independently of the paginated list; the child fetches it by id.
   */
  constructor() {
    effect(() => {
      const query = this.filters.bucketQuery;
      const settled = !query.isPending() && !query.isError();
      const ids = rowIds(this.findingListRows(), 'findingId');
      const first = firstRowToOpen(this.findingId(), ids, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(['/gardening', 'findings', first]), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }

  protected older(): void {
    if (this.filters.bucketQuery.hasNextPage() && !this.filters.bucketQuery.isFetchingNextPage()) {
      void this.filters.bucketQuery.fetchNextPage();
    }
  }
}
