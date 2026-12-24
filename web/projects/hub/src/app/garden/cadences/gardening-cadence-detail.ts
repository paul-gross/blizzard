import { ChangeDetectionStrategy, Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { injectProjectMarkerOf } from '../core/project-marker';
import { apply, form } from '@angular/forms/signals';
import { FLEET_CLOCK, errorMessage, injectPendingMutationVariables, isPendingFor, restingAsyncState, zoneOptions } from 'fleet/core';
import { createRefusalState, type EditBaseline, refusalLine, submitForm } from 'fleet/forms';
import { type KitAsyncStateValue } from 'fleet/kit';
import type { ComboOption } from 'fleet/kit/combobox';

import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { cadenceLifecycleMutationKey, editCadenceMutationKey } from '../../core/mutation-keys';
import { injectDomainUrgenciesQuery } from '../../core/urgencies.query';
import { injectHubCadenceErrandsQuery, injectHubCadencesQuery } from '../core/cadences.query';
import { injectHubRoutineScopesQuery, injectHubRoutinesQuery } from '../core/routines.query';
import { qualifierOf, refOfRecord } from '../core/garden-record.domain';
import { injectOwnRecordRef, injectRecordsQualified } from '../core/garden-record.route';
import { type Cadence, type CadenceDraft, type ChoreDraft, EMPTY_CADENCE_DRAFT, EMPTY_CHORE_DRAFT } from '../core/cadence.domain';
import { toChoreDraft, toChoresBaseline, toEditBaseline } from '../core/cadence.translate';
import { cadenceEditRules } from './cadence.form';
import { choreEditRules } from './chore.form';
import { type ChoresBaseline, injectChoreService } from './chore.service';
import { injectCadenceService } from './cadence.service';
import type { CadenceEditVars } from './cadence-edit.mutations';
import { type CadenceLifecycleVars, injectCadenceLifecycleMutation } from './cadence-lifecycle.mutations';
import { type CadencePanelVm, FleetCadencePanel } from './cadence-panel';
import {
  cadenceByRef,
  cadenceChore,
  cadenceLifecycleCapture,
  cadenceOverrideRetired,
  cadencePanelVm,
  type ChoreSession,
  choreFormVm,
  choreScopeOptions,
  choreScopesState,
  routineIdBySlug,
  whileEditing,
} from './gardening-cadence-detail.model';

/**
 * The selected cadence's detail — the right-hand child of `/gardening/cadences`. Mounted by both of that route's
 * children: the bare one, where it renders its own "nothing selected" state, and `:cadenceSlug`.
 *
 * It resolves the slug against the project's cadence list — the same cache-keyed read the list beside it holds — and
 * reads that cadence's errands by id. A container: it injects the reads and the edit and lifecycle mutations, and
 * forwards a plain view model to the presentational {@link FleetCadencePanel}.
 *
 * It owns the cadence edit: Edit captures the baseline — id, revision, and draft from one read — and a working copy of
 * its draft, and Save sends the working draft against that baseline, so a refresh of the read changes neither. A
 * refused save keeps both; Cancel, or selecting another cadence, ends the edit, and the next starts from a fresh read.
 *
 * It owns one chore session the same way: a chore edit captures the chores and revision it started from, and
 * Save sends the whole chore list rebuilt from that capture, so a cadence changed since is refused, not merged. A
 * remove captures them when its confirm opens. The chore form, the remove confirm, and the cadence edit are open one
 * at a time. A retire or enable is sent against the revision read when its confirmation opened, and only while that
 * cadence is still the one selected.
 */
@Component({
  selector: 'app-gardening-cadence-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetCadencePanel],
  templateUrl: './gardening-cadence-detail.html',
  styleUrl: '../core/gardening-detail-host.css',
})
export class GardeningCadenceDetail {
  protected readonly urgenciesQuery = injectDomainUrgenciesQuery();

  private readonly cadencesQuery = injectHubCadencesQuery();
  private readonly meQuery = injectMeQuery();
  private readonly choreService = injectChoreService();
  private readonly cadenceService = injectCadenceService();
  private readonly lifecycleMutation = injectCadenceLifecycleMutation();

  private readonly pendingEdits = injectPendingMutationVariables<CadenceEditVars>(editCadenceMutationKey);
  private readonly pendingLifecycle = injectPendingMutationVariables<CadenceLifecycleVars>(cadenceLifecycleMutationKey);

  /** The cadence the route names — its slug, with its project on All — or `null` on the bare child route. */
  private readonly routedCadence = injectOwnRecordRef('cadenceSlug');
  private readonly qualified = injectRecordsQualified();

  private readonly selected = computed<Cadence | null>(() =>
    cadenceByRef(this.routedCadence(), this.cadencesQuery.data() ?? []),
  );

  /** The project the panel's links to other records name: the cadence's own on All, none under a lens. */
  protected readonly recordProject = computed(() => qualifierOf(refOfRecord(this.selected()), this.qualified()));

  private readonly markerOf = injectProjectMarkerOf();

  /** The selected record's project marker — set on All with several projects. */
  protected readonly projectMarker = computed(() => this.markerOf()(this.selected()?.projectId));

  private readonly errandsQuery = injectHubCadenceErrandsQuery(() => this.selected()?.id ?? null);

  protected readonly canEdit = computed(() => hasPermission(this.meQuery.data(), 'cadence:edit'));

  protected readonly panelVm = computed<CadencePanelVm | null>(() => {
    const cadence = this.selected();
    return cadencePanelVm(cadence, cadenceOverrideRetired(cadence, this.pendingLifecycle()), this.errandsQuery.data(), this.errandsQuery);
  });

  protected readonly panelState = computed<KitAsyncStateValue>(() =>
    restingAsyncState(this.routedCadence() === null, this.cadencesQuery, this.selected() === null),
  );

  protected readonly actionError = signal<string | null>(null);

  protected readonly editPending = computed(() =>
    isPendingFor(this.pendingEdits(), (v) => v.cadenceId === this.selected()?.id),
  );

  protected readonly lifecyclePending = computed(() =>
    isPendingFor(this.pendingLifecycle(), (v) => v.cadenceId === this.selected()?.id),
  );

  /** What the cadence edit started from — `null` while no edit is under way. */
  private readonly editBaseline = signal<EditBaseline<CadenceDraft> | null>(null);
  private readonly editDraft = signal<CadenceDraft>(EMPTY_CADENCE_DRAFT);
  private readonly editRefusal = createRefusalState<CadenceDraft>();
  private readonly editTree = form(this.editDraft, (p) => {
    apply(p, cadenceEditRules);
    apply(p, this.editRefusal.schema);
  });

  /** The edit's field tree while an edit is under way. */
  protected readonly editForm = computed(() => whileEditing(this.editBaseline(), this.editTree));

  private readonly clock = inject(FLEET_CLOCK);
  /** The zones the edit offers, with their offsets as of opening it. */
  protected readonly zones = signal<readonly ComboOption[]>([]);

  protected onStartEdit(): void {
    const cadence = this.selected();
    if (cadence === null) return;
    const baseline = toEditBaseline(cadence);
    this.endForms();
    this.editRefusal.clear();
    this.editTree().reset({ ...baseline.draft });
    this.zones.set(zoneOptions(this.clock()));
    this.editBaseline.set(baseline);
  }

  protected async onSaveEdit(): Promise<void> {
    const baseline = this.editBaseline();
    if (baseline === null) return;
    const saved = await submitForm(this.editTree, (draft) => this.cadenceService.edit(baseline, draft), {
      refusalState: this.editRefusal,
      isCurrent: () => this.editBaseline() === baseline,
    });
    if (saved) this.editBaseline.set(null);
  }

  protected onCancelEdit(): void {
    this.editBaseline.set(null);
  }

  /** The chore edit under way — `null` while none is. */
  private readonly choreSession = signal<ChoreSession | null>(null);
  private readonly choreDraft = signal<ChoreDraft>(EMPTY_CHORE_DRAFT);
  private readonly choreRefusal = createRefusalState<ChoreDraft>();
  private readonly choreEditTree = form(this.choreDraft, (p) => {
    apply(p, choreEditRules);
    apply(p, this.choreRefusal.schema);
  });
  /** The chore removal awaiting confirmation: its key and the chores and revision it captured. */
  private readonly removal = signal<{ readonly key: string; readonly baseline: ChoresBaseline } | null>(null);

  private readonly routinesQuery = injectHubRoutinesQuery();
  /** The id of the routine the chore draft names, once the routine list knows its slug. */
  private readonly choreRoutineId = computed(() =>
    routineIdBySlug(this.choreDraft().routine, this.routinesQuery.data() ?? [], this.selected()),
  );
  private readonly choreRoutineScopes = injectHubRoutineScopesQuery(() => this.choreRoutineId());

  /** The chore form's field tree and scope options while a chore edit is under way. */
  protected readonly choreForm = computed(() => {
    const options = choreScopeOptions(this.choreRoutineScopes.data() ?? [], this.choreDraft().scopes);
    const state = choreScopesState(this.routinesQuery, this.choreRoutineId(), this.choreRoutineScopes, options);
    return choreFormVm(this.choreSession(), this.choreEditTree, options, state);
  });
  protected readonly removing = computed(() => this.removal()?.key ?? null);

  protected onStartEditChore(key: string): void {
    const chore = cadenceChore(this.selected(), key);
    if (chore !== null) this.beginChore(key, toChoreDraft(chore));
  }

  protected async onSaveChore(): Promise<void> {
    const session = this.choreSession();
    if (session === null) return;
    const { baseline, key } = session;
    const saved = await submitForm(this.choreEditTree, (draft) => this.choreService.edit(baseline, key, draft), {
      refusalState: this.choreRefusal,
      isCurrent: () => this.choreSession() === session,
    });
    if (saved) this.choreSession.set(null);
  }

  protected onCancelChore(): void {
    this.choreSession.set(null);
  }

  protected onStartRemoveChore(key: string): void {
    const cadence = this.selected();
    if (cadence === null) return;
    this.endForms();
    this.actionError.set(null);
    this.removal.set({ key, baseline: toChoresBaseline(cadence) });
  }

  protected async onConfirmRemoveChore(): Promise<void> {
    const removal = this.removal();
    if (removal === null) return;
    this.removal.set(null);
    const outcome = await this.choreService.remove(removal.baseline, removal.key);
    if (!outcome.ok) this.actionError.set(refusalLine(outcome, 'Remove chore failed.'));
  }

  protected onCancelRemoveChore(): void {
    this.removal.set(null);
  }

  private beginChore(key: string, draft: ChoreDraft): void {
    const cadence = this.selected();
    if (cadence === null) return;
    this.endForms();
    this.actionError.set(null);
    this.choreRefusal.clear();
    this.choreEditTree().reset({ ...draft });
    this.choreSession.set({ baseline: toChoresBaseline(cadence), key });
  }

  /** Ends every form and confirm under way, so one is open at a time. */
  private endForms(): void {
    this.editBaseline.set(null);
    this.choreSession.set(null);
    this.removal.set(null);
  }

  protected onRetire(): void {
    this.lifecycle(true, 'Retire failed.');
  }

  protected onEnable(): void {
    this.lifecycle(false, 'Enable failed.');
  }

  constructor() {
    // Selecting another cadence ends every form.
    effect(() => {
      this.routedCadence();
      untracked(() => this.endForms());
    });
  }

  /** The cadence and revision the open retire or enable confirmation acts on, captured as it opened. */
  private lifecycleCapture: { readonly cadenceId: string; readonly revision: number } | null = null;

  protected onConfirmOpened(): void {
    this.lifecycleCapture = cadenceLifecycleCapture(this.selected());
  }

  /** Sends the retire or enable against the revision its confirmation captured, never one read at confirm time. */
  private lifecycle(retired: boolean, fallback: string): void {
    const capture = this.lifecycleCapture;
    if (capture === null || capture.cadenceId !== this.selected()?.id) return;
    this.actionError.set(null);
    this.lifecycleMutation.mutate(
      { cadenceId: capture.cadenceId, revision: capture.revision, retired },
      { onError: (error: unknown) => this.actionError.set(errorMessage(error, fallback)) },
    );
  }
}
