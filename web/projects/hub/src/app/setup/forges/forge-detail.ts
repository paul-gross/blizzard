import { ChangeDetectionStrategy, Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { apply, form } from '@angular/forms/signals';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router } from '@angular/router';
import { asyncState, errorMessage, restingAsyncState } from 'fleet/core';
import { createRefusalState, type EditBaseline, submitForm } from 'fleet/forms';
import { type KitAsyncStateValue } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';
import { map } from 'rxjs';

import { injectCommandTarget } from '../../core/auth/command-target';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { ProjectLens } from '../../core/project-lens';
import { type ConfigFailure, configActions, failureFor } from '../config-actions.model';
import { detailCliCommand } from '../config-cli.model';
import { ConfigFieldTreeDialog } from '../config-field-tree-dialog';
import { lastChange, revisionRows } from '../../core/config-history/config-history.model';
import { injectConfigHistoryQuery } from '../config-history.query';
import { injectRecordCardCatalogues } from '../cards/record-cards.catalogues';
import { ConfigRecordPanel } from '../config-record-panel';
import { EMPTY_FORGE_DRAFT, type ForgeDraft } from './forge.domain';
import { forgeEditRules } from './forge.form';
import { injectForgeService } from './forge.service';
import { toForgeEditBaseline } from './forge.translate';
import { injectForgeLifecycleMutation } from './forges.mutations';
import { FORGE_FIELD_VIEWS, forgeRecordVm } from './forges.model';
import { injectForgeRecordQuery } from './forges.query';

@Component({
  selector: 'app-forge-detail', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigFieldTreeDialog, ConfigRecordPanel], templateUrl: './forge-detail.html',
})
export class ForgeDetailPage {
  protected readonly catalogues = injectRecordCardCatalogues(['repositories', 'workSources']);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly lens = inject(ProjectLens);
  private readonly viewport = inject(ViewportService);
  private readonly key = toSignal(this.route.paramMap.pipe(map((params) => params.get('key'))), { initialValue: null });
  private readonly forgeQuery = injectForgeRecordQuery(() => this.key());
  private readonly historyQuery = injectConfigHistoryQuery('forge', () => this.forgeQuery.data()?.id ?? null);
  private readonly meQuery = injectMeQuery();
  private readonly forgeService = injectForgeService();
  private readonly lifecycleMutation = injectForgeLifecycleMutation();
  protected readonly fields = FORGE_FIELD_VIEWS;
  protected readonly vm = computed(() => forgeRecordVm(this.forgeQuery.data()));
  protected readonly state = computed<KitAsyncStateValue>(() => restingAsyncState(this.key() === null, this.forgeQuery, this.vm() === null));
  protected readonly lastChange = computed(() => lastChange(this.historyQuery.data()));
  protected readonly revisions = computed(() => revisionRows(this.historyQuery.data()));
  protected readonly revisionsState = computed<KitAsyncStateValue>(() => asyncState(this.historyQuery, this.revisions().length === 0));
  private readonly commandTarget = injectCommandTarget();
  protected readonly cliCommand = computed(() => detailCliCommand(this.viewport.mode(), 'forge', this.forgeQuery.data()?.slug, this.commandTarget()));
  protected readonly actions = computed(() => configActions(this.viewport.mode(), hasPermission(this.meQuery.data(), 'config:edit'), this.forgeQuery.data()));
  /** What the edit started from — `null` while no edit is under way. A refresh of the read does not replace it. */
  protected readonly editBaseline = signal<EditBaseline<ForgeDraft> | null>(null);
  private readonly editDraft = signal<ForgeDraft>(EMPTY_FORGE_DRAFT);
  private readonly editRefusal = createRefusalState<ForgeDraft>();
  protected readonly editTree = form(this.editDraft, (p) => {
    apply(p, forgeEditRules);
    apply(p, this.editRefusal.schema);
  });
  private readonly pendingKey = signal<string | null>(null);
  private readonly failure = signal<ConfigFailure | null>(null);
  protected readonly busy = computed(() => this.pendingKey() !== null && this.pendingKey() === this.key());
  protected readonly actionError = computed(() => failureFor(this.failure(), this.key()));

  constructor() {
    // Selecting another forge ends the edit.
    effect(() => {
      this.key();
      untracked(() => this.editBaseline.set(null));
    });
    effect(() => {
      const forge = this.forgeQuery.data();
      if (forge && this.key() !== null && this.key() !== forge.id) {
        void this.router.navigate(this.lens.link(['/setup', 'forges', forge.id]), { replaceUrl: true, queryParamsHandling: 'preserve' });
      }
    });
  }

  protected onEdit(): void {
    const record = this.forgeQuery.data();
    if (!record) return;
    const baseline = toForgeEditBaseline(record);
    this.editRefusal.clear();
    this.editTree().reset({ ...baseline.draft });
    this.editBaseline.set(baseline);
  }
  protected async onSave(): Promise<void> {
    const baseline = this.editBaseline();
    if (baseline === null) return;
    const saved = await submitForm(this.editTree, (draft) => this.forgeService.edit(baseline, draft), {
      refusalState: this.editRefusal,
      isCurrent: () => this.editBaseline() === baseline,
    });
    if (saved) this.editBaseline.set(null);
  }
  protected onLifecycle(verb: 'retire' | 'enable'): void {
    const record = this.forgeQuery.data();
    if (!record) return;
    this.pendingKey.set(record.id);
    this.failure.set(null);
    this.lifecycleMutation.mutate({ forgeId: record.id, revision: record.revision, retired: verb === 'retire' }, {
      onError: (error) => this.failure.set({ key: record.id, message: errorMessage(error, `${verb} failed.`) }),
      onSettled: () => this.pendingKey.set(null),
    });
  }
}
