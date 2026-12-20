import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { apply, form } from '@angular/forms/signals';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute } from '@angular/router';
import { asyncState, errorMessage, injectPendingMutationVariables, isPendingFor, restingAsyncState } from 'fleet/core';
import { createRefusalState, submitForm, type EditBaseline } from 'fleet/forms';
import { ViewportService } from 'fleet/viewport';
import { map } from 'rxjs';
import { injectCommandTarget } from '../../core/auth/command-target';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { injectDomainUrgenciesQuery } from '../../core/urgencies.query';
import { EMPTY_URGENCY_DRAFT, type UrgencyDraft } from './urgency.domain';
import { urgencyEditRules } from './urgency.form';
import { toDraft, toEditBaseline, URGENCY_RECORD_KIND } from './urgency.translate';
import { injectUrgencyService } from './urgency.service';
import { lastChange, revisionRows } from '../../core/config-history/config-history.model';
import { injectConfigHistoryQuery } from '../config-history.query';
import { urgencyOptions } from './urgencies.model';
import {
  injectDefaultUrgencyMutation, injectUrgencyLifecycleMutation, urgencyDefaultMutationKey, urgencyLifecycleMutationKey, type UrgencyLifecycleVars,
} from './urgencies.mutations';
import { type ConfigFailure, failureFor } from '../config-actions.model';
import {
  canMakeDefault, defaultDestination, effectiveDefaultId, retireSnapshot, toRetireSnapshot, urgencyActions, urgencyCliCommand, urgencyDestinations, urgencyImageError, urgencyImageUrl,
  urgencyLifecycleVars, urgencyRecordVm, type UrgencyRetireSnapshot,
} from './urgency-detail.model';
import { injectDomainUrgencyQuery, injectSettingsQuery } from './urgencies.query';
import { injectUrgencyIconDataUrlState } from '../../core/urgency-icon.query';
import { urgencyIconRef } from '../../core/urgencies.model';
import { UrgencyDetailView } from './urgency-detail-view';

@Component({ selector: 'app-urgency-detail', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UrgencyDetailView], templateUrl: './urgency-detail.html' })
export class UrgencyDetail {
  private readonly route = inject(ActivatedRoute);
  private readonly viewport = inject(ViewportService);
  private readonly me = injectMeQuery();
  private readonly all = injectDomainUrgenciesQuery();
  private readonly key = toSignal(this.route.paramMap.pipe(map((params) => params.get('key'))), { initialValue: null });
  private readonly query = injectDomainUrgencyQuery(() => this.key());
  private readonly image = injectUrgencyIconDataUrlState(() => urgencyIconRef(this.query.data()));
  private readonly history = injectConfigHistoryQuery(URGENCY_RECORD_KIND, () => this.query.data()?.id ?? null);
  private readonly urgencyService = injectUrgencyService();
  private readonly editDraft = signal<UrgencyDraft>({ ...EMPTY_URGENCY_DRAFT });
  private readonly editRefusal = createRefusalState<UrgencyDraft>();
  protected readonly editForm = form(this.editDraft, (p) => {
    apply(p, urgencyEditRules);
    apply(p, this.editRefusal.schema);
  });
  private readonly lifecycleMutation = injectUrgencyLifecycleMutation();
  private readonly pendingLifecycles = injectPendingMutationVariables<UrgencyLifecycleVars>(urgencyLifecycleMutationKey);
  protected readonly recordId = computed(() => this.query.data()?.id ?? null);
  private readonly settings = injectSettingsQuery();
  private readonly defaultMutation = injectDefaultUrgencyMutation();
  private readonly pendingDefaults = injectPendingMutationVariables<{ key: string; revision: number }>(urgencyDefaultMutationKey);
  private readonly defaultKey = computed(() => effectiveDefaultId(this.pendingDefaults(), this.settings.data()?.defaultId));
  protected readonly canMakeDefault = computed(() =>
    canMakeDefault(this.viewport.mode(), hasPermission(this.me.data(), 'config:edit'), this.query.data(), this.defaultKey()));
  protected readonly defaultBusy = computed(() => this.pendingDefaults().length > 0 || !this.settings.data());
  protected readonly editOpen = signal(false);
  protected readonly editRevision = signal<EditBaseline<UrgencyDraft> | null>(null);
  private readonly retireRevision = signal<UrgencyRetireSnapshot | null>(null);
  protected readonly retireDialog = computed(() => retireSnapshot(this.retireRevision(), this.recordId()));
  private readonly failure = signal<ConfigFailure | null>(null);
  protected readonly actionError = computed(() => failureFor(this.failure(), this.recordId()));
  protected readonly destination = signal('');
  protected readonly vm = computed(() => urgencyRecordVm(this.query.data()));
  protected readonly shown = computed(() => toDraft(this.query.data(), urgencyImageUrl(this.image())));
  protected readonly actions = computed(() => urgencyActions(
    this.viewport.mode(), hasPermission(this.me.data(), 'config:edit'), this.query.data(), this.shown(),
  ));
  protected readonly imageError = computed(() => urgencyImageError(this.query.data(), this.actions(), this.image()));
  protected readonly destinations = computed(() => urgencyDestinations(this.all.data() ?? [], this.query.data()?.id));
  protected readonly destinationOptions = computed(() => urgencyOptions(this.destinations()));
  protected readonly busy = computed(() => isPendingFor(this.pendingLifecycles(), (vars) => vars.key === this.recordId()));
  protected readonly state = computed(() => restingAsyncState(this.key() === null, this.query, this.vm() === null));
  protected readonly changes = computed(() => revisionRows(this.history.data()));
  protected readonly changesState = computed(() => asyncState(this.history, this.changes().length === 0));
  protected readonly lastChange = computed(() => lastChange(this.history.data()));
  private readonly commandTarget = injectCommandTarget();
  protected readonly cli = computed(() => urgencyCliCommand(this.viewport.mode(), this.query.data(), this.commandTarget()));
  protected onMakeDefault(): void {
    const record = this.query.data(); const settings = this.settings.data();
    if (!this.canMakeDefault() || this.defaultBusy() || !record || !settings) return;
    this.failure.set(null);
    void this.defaultMutation.mutateAsync({ key: record.id, revision: settings.revision })
      .catch((e: unknown) => this.failure.set({ key: record.id, message: errorMessage(e, 'Default change failed.') }));
  }
  protected onEdit(): void {
    const record = this.query.data(); const shown = this.shown();
    if (!record || !shown || !this.actions()?.edit) return;
    this.editRevision.set(toEditBaseline(record, shown));
    this.editRefusal.clear();
    this.editForm().reset({ ...shown }); this.editOpen.set(true);
  }
  protected async onSave(): Promise<void> {
    const record = this.query.data(); const baseline = this.editRevision();
    if (!record || !baseline || baseline.id !== record.id || !this.actions()) return;
    const saved = await submitForm(this.editForm, (draft) => this.urgencyService.edit(baseline, draft), {
      refusalState: this.editRefusal,
      isCurrent: () => this.editRevision() === baseline,
    });
    if (saved) this.editOpen.set(false);
  }
  protected onLifecycle(verb: 'retire' | 'enable'): void {
    const record = this.query.data(); const actions = this.actions();
    if (!record || !actions || this.busy() || (verb === 'retire' && actions.retireBlocked)) return;
    if (verb === 'retire') {
      this.destination.set(defaultDestination(this.destinations()));
      this.failure.set(null);
      this.retireRevision.set(toRetireSnapshot(record));
    } else this.submitLifecycle(false);
  }
  protected submitLifecycle(retired: boolean): void {
    const record = this.query.data(); const actions = this.actions();
    if (!record || !actions || this.busy() || (retired && actions.retireBlocked)) return;
    const snapshot = this.retireDialog();
    const vars = urgencyLifecycleVars(record, snapshot, retired, this.destination());
    if (!vars) return;
    this.failure.set(null);
    void this.lifecycleMutation.mutateAsync(vars).then(
      () => { if (snapshot !== null && this.retireRevision() === snapshot) this.retireRevision.set(null); },
      (e: unknown) => this.failure.set({ key: vars.key, message: errorMessage(e, 'Lifecycle change failed.') }),
    );
  }
  protected closeRetire(): void { this.retireRevision.set(null); }
  protected setDestination(value: string): void { this.destination.set(value); }
}
