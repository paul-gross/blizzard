import { type CdkDragDrop } from '@angular/cdk/drag-drop';
import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { apply, form } from '@angular/forms/signals';
import { Router, RouterOutlet } from '@angular/router';
import { asyncState, errorMessage, injectPendingMutationVariables, type Urgency } from 'fleet/core';
import { createRefusalState, submitForm } from 'fleet/forms';
import { KitMasterDetail, KitPanel } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';
import { injectCommandTarget } from '../../core/auth/command-target';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { injectDomainUrgenciesQuery } from '../../core/urgencies.query';
import { ProjectLens } from '../../core/project-lens';
import { injectChildRouteParam, injectQueryFilters } from '../../core/route-state';
import { EMPTY_URGENCY_DRAFT, type UrgencyDraft, type UrgencyMove } from './urgency.domain';
import { urgencyCreateRules } from './urgency.form';
import { injectUrgencyService } from './urgency.service';
import { LIFECYCLE_FILTER_PARAM, lifecycleFilterParam, parseLifecycleFilter } from '../config-filter.model';
import { overlayUrgencies, urgencyPosition, visibleUrgencies } from './urgencies.model';
import { injectPositionUrgencyMutation, urgencyDefaultMutationKey, urgencyPositionMutationKey } from './urgencies.mutations';
import { UrgenciesList } from './urgencies-list';

@Component({
  selector: 'app-urgencies-page', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMasterDetail, KitPanel, RouterOutlet, UrgenciesList],
  templateUrl: './urgencies-page.html', styleUrls: ['../config-page-host.css', './urgencies-page.css'],
})
export class UrgenciesPage {
  private readonly query = injectDomainUrgenciesQuery();
  private readonly me = injectMeQuery();
  private readonly filters = injectQueryFilters();
  private readonly router = inject(Router);
  private readonly lens = inject(ProjectLens);
  private readonly viewport = inject(ViewportService);
  private readonly urgencyService = injectUrgencyService();
  private readonly createDraft = signal<UrgencyDraft>({ ...EMPTY_URGENCY_DRAFT });
  private readonly createRefusal = createRefusalState<UrgencyDraft>();
  protected readonly createForm = form(this.createDraft, (p) => {
    apply(p, urgencyCreateRules);
    apply(p, this.createRefusal.schema);
  });
  private readonly positionMutation = injectPositionUrgencyMutation();
  private readonly pendingMoves = injectPendingMutationVariables<UrgencyMove>(urgencyPositionMutationKey);
  private readonly pendingDefaults = injectPendingMutationVariables<{ key: string; revision: number }>(urgencyDefaultMutationKey);
  protected readonly createOpen = signal(false);
  protected readonly actionError = signal<string | null>(null);
  protected readonly selected = injectChildRouteParam('key');
  protected readonly commandTarget = injectCommandTarget();
  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');
  protected readonly canEdit = computed(() => !this.mobile() && hasPermission(this.me.data(), 'config:edit'));
  protected readonly lifecycle = computed(() => parseLifecycleFilter(this.filters.read(LIFECYCLE_FILTER_PARAM)));
  private readonly overlaid = computed(() => overlayUrgencies(this.query.data() ?? [], this.pendingMoves(), this.pendingDefaults()));
  protected readonly rows = computed(() => visibleUrgencies(this.overlaid(), this.lifecycle()));
  protected readonly state = computed(() => asyncState(this.query, this.rows().length === 0));
  protected readonly pending = computed(() => this.positionMutation.isPending());
  protected onFilter(value: string): void { this.filters.patch({ [LIFECYCLE_FILTER_PARAM]: lifecycleFilterParam(value) }); }
  protected onPick(key: string): void { void this.router.navigate(this.lens.link(['/setup', 'urgencies', key]), { queryParamsHandling: 'preserve' }); }
  protected onBack(): void { void this.router.navigate(this.lens.link(['/setup', 'urgencies']), { queryParamsHandling: 'preserve' }); }
  protected openCreate(): void {
    this.createRefusal.clear();
    this.createForm().reset({ ...EMPTY_URGENCY_DRAFT });
    this.createOpen.set(true);
  }
  protected async onCreate(): Promise<void> {
    if (!this.canEdit()) return;
    let createdId: string | null = null;
    const saved = await submitForm(this.createForm, (draft) => this.urgencyService.create(draft, (id) => { createdId = id; }), {
      refusalState: this.createRefusal,
    });
    if (saved && createdId !== null) {
      this.createOpen.set(false); this.onPick(createdId);
    }
  }
  protected onDrop(event: CdkDragDrop<readonly Urgency[]>): void {
    if (!this.canEdit() || this.lifecycle() !== 'active' || this.pending()) return;
    const body = urgencyPosition(this.rows(), event.previousIndex, event.currentIndex);
    if (!body) return;
    this.actionError.set(null);
    this.positionMutation.mutate(body, { onError: (e) => this.actionError.set(errorMessage(e, 'Reorder failed.')) });
  }
}
