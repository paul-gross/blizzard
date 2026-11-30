import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { form } from '@angular/forms/signals';
import { asyncState } from 'fleet/core';
import { submitForm } from 'fleet/forms';
import { KitButton, KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';
import { FleetRoutineList, type RoutineListRowVm } from './routine-list';
import type { GraphSummary } from '../../graphs/graph.domain';
import { injectHubGraphsQuery } from '../../graphs/graphs.query';
import { EMPTY_ROUTINE_CREATE_DRAFT, type Routine, type RoutineCreateDraft } from '../core/routine.domain';
import { injectHubRoutinesQuery } from '../core/routines.query';

import { injectChildRouteParam } from '../../core/route-state';
import { presentRoutineSlug, routineListRows } from './gardening-routines-page.model';
import { ProjectLens } from '../../core/project-lens';
import { injectLensedProject } from '../../core/lensed-project';
import { firstRowToOpen } from '../../core/first-row';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { injectDomainUrgenciesQuery } from '../../core/urgencies.query';
import { RoutineCreateForm } from './routine-create-form';
import { routineCreateRules } from './routine.form';
import { injectRoutineService } from './routine.service';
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
  imports: [RoutineCreateForm, KitButton, FleetRoutineList, KitMasterDetail, KitPanel, RouterOutlet],
  templateUrl: './gardening-routines-page.html',
  styleUrl: './gardening-routines-page.css',
})
export class GardeningRoutinesPage {
  protected readonly urgenciesQuery = injectDomainUrgenciesQuery();
  private readonly meQuery = injectMeQuery();
  private readonly routineService = injectRoutineService();
  protected readonly canEdit = computed(() => hasPermission(this.meQuery.data(), 'graph:edit'));
  protected readonly creating = signal(false);
  private readonly createDraft = signal<RoutineCreateDraft>(EMPTY_ROUTINE_CREATE_DRAFT);
  protected readonly createForm = form(this.createDraft, routineCreateRules);

  protected openCreate(): void {
    this.createForm().reset({ ...EMPTY_ROUTINE_CREATE_DRAFT });
    this.creating.set(true);
  }

  /** Saves the create draft; once it settles, closes the form and opens the created routine. */
  protected async onCreate(): Promise<void> {
    const slug = this.createDraft().slug;
    if (await submitForm(this.createForm, (draft) => this.routineService.create(draft))) {
      this.creating.set(false);
      this.selectRoutine(slug);
    }
  }

  private readonly lens = inject(ProjectLens);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  private readonly project = injectLensedProject();

  /** The project every row listed here belongs to: its name once read, its slug until then. */
  protected readonly projectName = computed(() => this.project()?.name ?? this.lens.slug() ?? '');

  private readonly routinesQuery = injectHubRoutinesQuery();
  private readonly graphsQuery = injectHubGraphsQuery();

  private readonly routines = computed<readonly Routine[]>(() => this.routinesQuery.data() ?? []);
  private readonly graphs = computed<readonly GraphSummary[]>(() => this.graphsQuery.data() ?? []);

  /** The `routineSlug` the active detail child names (`route-state.ts`). */
  protected readonly routineSlugParam = injectChildRouteParam('routineSlug');

  /** The effective selection: the route param if it still names a routine the
   * loaded data actually has, else `null` — never a stale highlight left over from
   * a routine that no longer exists. */
  protected readonly selectedRoutineSlug = computed<string | null>(() =>
    presentRoutineSlug(this.routineSlugParam(), this.routines()),
  );

  protected selectRoutine(slug: string): void {
    void this.router.navigate(this.lens.link(['/gardening', 'routines', slug]), { queryParamsHandling: 'preserve' });
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'routines']), { queryParamsHandling: 'preserve' });
  }

  protected readonly listRows = computed<readonly RoutineListRowVm[]>(() =>
    routineListRows(this.routines(), this.graphs(), this.graphsQuery),
  );

  protected readonly listState = computed<KitAsyncStateValue>(() =>
    asyncState(this.routinesQuery, this.routines().length === 0),
  );

  constructor() {
    effect(() => {
      const settled = !this.routinesQuery.isPending() && !this.routinesQuery.isError();
      const slugs = rowIds(this.listRows(), 'slug');
      const first = firstRowToOpen(this.routineSlugParam(), slugs, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(['/gardening', 'routines', first]), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
