import { ChangeDetectionStrategy, Component, computed, effect, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { FLEET_CLOCK, asyncState } from 'fleet/core';
import { KitMasterDetail, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';
import { FleetScopeList, type ScopeRowVm } from './scope-list';
import { injectHubScopesQuery } from '../core/scopes.query';

import { injectChildRecordKey, injectRecordsQualified } from '../core/garden-record.route';
import { parseRecordKey, recordCommands } from '../core/garden-record.domain';
import { presentScopeKey, scopeRows } from './gardening-scopes-page.model';
import { ProjectLens } from '../../core/project-lens';
import { firstRowToOpen } from '../../core/first-row';
import { defaultRoutineWindow } from '../core/routine-window';
import type { Scope } from '../core/scope.domain';
import { injectHubScopeSweepsQuery } from '../runs/garden-runs.query';
import { injectProjectMarkerOf } from '../core/project-marker';
import { rowIds } from '../../core/row-ids.model';

/**
 * The `/gardening/scopes` sub-tab (`blizzard-product:/delivered/garden/user-interface.md` §Declaring
 * and running a routine) — the scope list, beside a `<router-outlet>` holding whichever
 * scope the URL names (`gardening-scope-detail.ts`).
 *
 * The list is the parent route and the detail its child, so picking a row swaps only
 * the pane beside the list: this component, its scroll position, and any filter state
 * a sibling tab holds all survive a selection where a flat pair of routes onto one
 * component would have rebuilt them (`route-state.ts`). It owns the right column's
 * panel chrome too, so the frame around the detail never blinks on a pick.
 *
 * A container: it injects the scope query and forwards plain view models to the
 * presentational {@link FleetScopeList}, which injects no query of its own.
 */
@Component({
  selector: 'app-gardening-scopes-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetScopeList, KitMasterDetail, KitPanel, RouterOutlet],
  templateUrl: './gardening-scopes-page.html',
  styleUrl: './gardening-scopes-page.css',
})
export class GardeningScopesPage {
  private readonly lens = inject(ProjectLens);

  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');

  private readonly scopesQuery = injectHubScopesQuery();
  private readonly window = defaultRoutineWindow(inject(FLEET_CLOCK)());
  private readonly runsQuery = injectHubScopeSweepsQuery(() => this.window.since);

  private readonly scopes = computed<readonly Scope[]>(() => this.scopesQuery.data() ?? []);

  /** Whether the board is on All, where a scope is addressed by its project plus its slug. */
  private readonly qualified = injectRecordsQualified();

  /** The routed record's row key: its slug under a lens, its project plus slug on All (`route-state.ts`). The
   * selection lives on the active detail child's route, not this one's; a scope has no id of its own, its slug *is*
   * the id, inside its project. */
  protected readonly routedKey = injectChildRecordKey('scopeSlug');

  /** The effective selection: the route's scope if it still names a scope the loaded
   * data actually has, else `null` — never a stale highlight left over from a scope
   * that no longer exists. */
  protected readonly selectedScopeKey = computed<string | null>(() =>
    presentScopeKey(this.routedKey(), this.scopes(), this.qualified()),
  );

  protected selectScope(key: string): void {
    void this.router.navigate(this.lens.link(this.commandsOf(key)), { queryParamsHandling: 'preserve' });
  }

  private commandsOf(key: string): readonly string[] {
    return recordCommands('scopes', parseRecordKey(key)!);
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/gardening', 'scopes']), { queryParamsHandling: 'preserve' });
  }

  private readonly markerOf = injectProjectMarkerOf();

  protected readonly scopeRows = computed<readonly ScopeRowVm[]>(() =>
    scopeRows(this.scopes(), this.runsQuery.data(), this.window, this.qualified(), this.markerOf()),
  );

  protected readonly scopesState = computed<KitAsyncStateValue>(() =>
    asyncState(this.scopesQuery, this.scopeRows().length === 0),
  );

  constructor() {
    effect(() => {
      const settled = !this.scopesQuery.isPending() && !this.scopesQuery.isError();
      const keys = rowIds(this.scopeRows(), 'key');
      const first = firstRowToOpen(this.routedKey(), keys, settled, this.mobile());
      if (first === null) return;
      void this.router.navigate(this.lens.link(this.commandsOf(first)), {
        replaceUrl: true,
        queryParamsHandling: 'preserve',
      });
    });
  }
}
