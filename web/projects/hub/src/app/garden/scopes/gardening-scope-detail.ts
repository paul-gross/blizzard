import { ChangeDetectionStrategy, Component, computed, effect, inject, Injector, signal, untracked } from '@angular/core';
import { injectProjectMarkerOf } from '../core/project-marker';
import {
  FLEET_CLOCK,
  asyncStateOf,
  errorMessage,
  injectPendingMutationVariables,
  isPendingFor,
  restingAsyncState,
} from 'fleet/core';
import { submitForm } from 'fleet/forms';
import { type KitAsyncStateValue } from 'fleet/kit';
import { FleetScopePanel, type RelatedRoutineVm, type ScopePanelVm } from './scope-panel';
import { relatedRoutineRows, sameSlugProjects, scopeByRef, scopeEditBaseline, scopeIdentity, scopeLifecycleCapture, scopeOverrideRetired, scopePanelVm } from './gardening-scope-detail.model';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { type ScopeEditVars } from './scope-edit.mutations';
import { EMPTY_SCOPE_DESCRIPTION_DRAFT, type Scope, type ScopeDescriptionBaseline } from '../core/scope.domain';
import { createScopeDescriptionEditor, type ScopeDescriptionEditor } from './scope-description-editor';
import { injectScopeService } from './scope.service';
import { injectHubRoutinesAsScopeRoutinesQuery } from '../core/routines.query';
import { injectHubScopesQuery, injectHubScopeRoutinesQuery } from '../core/scopes.query';
import { type GardenRecordRef, qualifierOf, recordKey, refOfRecord } from '../core/garden-record.domain';
import { injectOwnRecordRef, injectRecordsQualified } from '../core/garden-record.route';
import { injectScopeLifecycleMutation, type ScopeLifecycleVars } from './scope-lifecycle.mutations';
import { editScopeMutationKey, scopeLifecycleMutationKey } from '../../core/mutation-keys';
import { defaultRoutineWindow } from '../core/routine-window';
import { injectHubScopeSweepsQuery } from '../runs/garden-runs.query';
import { scopeSwept } from './gardening-scopes-page.model';

/**
 * The selected scope's own detail — the right-hand child of `/gardening/scopes`
 * (`gardening-scopes-page.ts` owns the list beside it). Mounted by both of that
 * route's children: the bare one, where it renders its own "nothing selected"
 * empty state, and `:scopeSlug`.
 *
 * A container: it injects the reads and the two write mutations, and forwards a
 * plain view model to the presentational {@link FleetScopePanel}. It shares no
 * state with the list beside it — every read here is the same cache-keyed query
 * that list already holds, so resolving the routed scope independently costs no
 * second fetch and keeps the two halves free of a seam between them.
 *
 * The routines read is not dead weight even though this pane shows no routine of
 * its own: `FleetScopePanel` renders the routines related to the selected scope
 * (`scopePanelVm`'s own `relatedRoutines`), resolving each id the dedicated
 * scope-routines read returns into a name and its default-ness off this already-held
 * list — do not "clean up" what looks like an unused query.
 *
 * Scopes are editable and retire/enable-able, gated on `routine:edit` (the
 * same permission the hub's scope routes require) — `graph-detail.ts`'s
 * own `canEdit`/`actionError` shape, transliterated to scopes.
 */
@Component({
  selector: 'app-gardening-scope-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetScopePanel],
  templateUrl: './gardening-scope-detail.html',
  styleUrl: '../core/gardening-detail-host.css',
})
export class GardeningScopeDetail {
  private readonly routinesQuery = injectHubRoutinesAsScopeRoutinesQuery();
  private readonly scopesQuery = injectHubScopesQuery();
  private readonly tenantScopesQuery = injectHubScopesQuery(() => 'tenant');
  private readonly window = defaultRoutineWindow(inject(FLEET_CLOCK)());
  /** The runs window's read, the list beside this pane's own — for when the selected scope was last swept. */
  private readonly runsQuery = injectHubScopeSweepsQuery(() => this.window.since);

  /** Whether the selected scope belongs to a project — the gate on the routines that tend it. */
  protected readonly selectedHasProject = computed(() => this.selectedRef()?.project != null);

  /** The other projects holding a scope of the selected scope's slug. */
  protected readonly sameSlugIn = computed(() =>
    sameSlugProjects(this.selectedScope(), this.tenantScopesQuery.data() ?? []),
  );
  private readonly meQuery = injectMeQuery();
  private readonly scopeService = injectScopeService();
  private readonly scopeLifecycleMutation = injectScopeLifecycleMutation();

  /** Every scope slug a Retire/Enable mutation is currently pending for, with its
   * variables (`bzh:frontend-pending-override`), so {@link overrideRetired} reads the
   * fired direction; pinned by `gardening-scope-detail.spec.ts`'s "renders the retired
   * override while Retire is pending…" and "renders the enabled override while Enable
   * is pending…". */
  private readonly pendingScopeLifecycle = injectPendingMutationVariables<ScopeLifecycleVars>(scopeLifecycleMutationKey);

  /** Every scope slug a description edit is currently pending for. */
  private readonly pendingScopeEdits = injectPendingMutationVariables<ScopeEditVars>(editScopeMutationKey);

  private readonly scopes = computed<readonly Scope[]>(() => this.scopesQuery.data() ?? []);

  /** The scope the route names — its slug, with its project on All — or `null` on the bare child route. */
  private readonly routedScope = injectOwnRecordRef('scopeSlug');
  private readonly qualified = injectRecordsQualified();

  private readonly selectedScope = computed<Scope | null>(() => scopeByRef(this.routedScope(), this.scopes()));

  /** The project the panel's links to other records name: the scope's own on All, none under a lens. */
  protected readonly recordProject = computed(() => qualifierOf(this.selectedRef(), this.qualified()));

  private readonly markerOf = injectProjectMarkerOf();

  /** The selected record's project marker — set on All with several projects. */
  protected readonly projectMarker = computed(() => this.markerOf()(this.selectedScope()?.projectId));

  /** The selected scope addressed by its own project and slug — what every by-name call goes by. */
  private readonly selectedRef = computed<GardenRecordRef | null>(() => refOfRecord(this.selectedScope()));

  private readonly scopeRoutinesQuery = injectHubScopeRoutinesQuery(this.selectedRef);

  /** Whether the current identity may author scopes (`routine:edit`, admin-tier — the
   * same permission the scope write routes require server-side); `null`/pending
   * resolves to `false`, `graph-detail.ts`'s own `canEdit`. */
  protected readonly canEditScopes = computed(() => hasPermission(this.meQuery.data(), 'routine:edit'));

  /** What an edit of the selected scope would start from now; `null` with none to guard it. */
  private readonly selectedBaseline = computed(() => scopeEditBaseline(this.selectedScope()));

  protected readonly canEditDescription = computed(() => this.canEditScopes() && this.selectedBaseline() !== null);

  /** The selected scope's related routines, each resolved to a name and its
   * default-ness off the already-held routines list — `null` until both that
   * list and the scope-routines read resolve: gating on the id read alone would
   * let it settle first and render every entry as its bare id with no name and no
   * default marked, which self-corrects once `routinesQuery` catches up but reads as
   * a wrong, settled answer in between. */
  private readonly relatedRoutines = computed<readonly RelatedRoutineVm[] | null>(() =>
    relatedRoutineRows(this.scopeRoutinesQuery.data(), this.selectedScope(), this.routinesQuery.data()),
  );

  protected readonly relatedRoutinesState = computed<KitAsyncStateValue>(() =>
    asyncStateOf([this.scopeRoutinesQuery, this.routinesQuery], (this.relatedRoutines()?.length ?? 0) === 0),
  );

  /**
   * The selected scope's `retired` flag as it will read once a currently pending
   * Retire/Enable settles (`bzh:frontend-pending-override`) — `null` while nothing
   * overrides `scope.retired`, computed purely off {@link pendingScopeLifecycle}'s
   * own variables, never a cache read or write.
   *
   * Total in both directions: `blizzard-context:/domain/routines-and-scopes.md`
   * §The retired brake.
   */
  protected readonly overrideRetired = computed<boolean | null>(() =>
    scopeOverrideRetired(this.selectedScope(), this.pendingScopeLifecycle()),
  );

  /** The selected scope's panel view model: real `retired`, overridden
   * `renderedRetired` — see `ScopePanelVm`. */
  protected readonly scopePanelVm = computed<ScopePanelVm | null>(() =>
    scopePanelVm(
      this.selectedScope(),
      this.overrideRetired(),
      this.relatedRoutines(),
      scopeSwept(this.selectedRef(), this.runsQuery.data(), this.window),
    ),
  );

  /** "Nothing selected" is its own rest state, branched before the read's own
   * pending/error/empty triad (`bzh:frontend-empty-state-gated`). */
  protected readonly scopePanelState = computed<KitAsyncStateValue>(() =>
    restingAsyncState(this.routedScope() === null, this.scopesQuery, this.selectedScope() === null),
  );

  /** Set on a failed edit/retire/enable; cleared at the start of the next attempt. */
  protected readonly scopeActionError = signal<string | null>(null);

  /** Whether a description edit is in flight for the selected scope, threaded to
   * {@link FleetScopePanel}'s Save button — scoped to the selected slug, since this
   * detail persists across a scope-to-scope nav. */
  protected readonly editPending = computed(() =>
    isPendingFor(this.pendingScopeEdits(), (v) => this.isSelected(v.scope)),
  );

  /** Whether a retire/enable is in flight for the selected scope, threaded to
   * {@link FleetScopePanel}'s Re-enable/Retire buttons — only one of the two is ever
   * shown for the scope's current lifecycle state, so disabling both while either is
   * in flight is correct. */
  protected readonly lifecyclePending = computed(() =>
    isPendingFor(this.pendingScopeLifecycle(), (v) => this.isSelected(v.scope)),
  );

  private isSelected(scope: GardenRecordRef): boolean {
    const selected = this.selectedRef();
    return selected !== null && recordKey(selected) === recordKey(scope);
  }

  /** The identity of the scope whose description is open for editing — `null` while none is. */
  private readonly editingScope = signal<string | null>(null);

  private readonly selectedIdentity = computed(() => scopeIdentity(this.selectedScope()));

  protected readonly isEditing = computed(() => {
    const editing = this.editingScope();
    return editing !== null && editing === this.selectedIdentity();
  });

  private readonly injector = inject(Injector);
  /** The editor the panel renders. */
  protected readonly editor = signal(createScopeDescriptionEditor(this.injector));
  /** The editors with a save in flight, by scope identity: reopening that scope finds its editor still submitting. */
  private readonly saving = new Map<string, ScopeDescriptionEditor>();

  /** Picking another scope closes the editor. */
  private readonly closeOnPick = effect(() => {
    const selected = this.selectedIdentity();
    untracked(() => {
      if (this.editingScope() !== null && this.editingScope() !== selected) this.closeEditor();
    });
  });

  /** Drops the draft, so reopening finds the saved description — unless its save is still in flight, which keeps the
   * editor as it is until that save settles. */
  private closeEditor(): void {
    this.editingScope.set(null);
    if (this.editor().form().submitting()) return;
    this.editor().refusal.clear();
    this.editor().baseline.set(null);
    this.editor().draft.set(EMPTY_SCOPE_DESCRIPTION_DRAFT);
  }

  protected onEditStart(): void {
    const identity = this.selectedIdentity();
    const baseline = this.selectedBaseline();
    if (identity === null || baseline === null) return;
    const inFlight = this.saving.get(identity);
    if (inFlight === undefined) this.openFresh(baseline);
    else this.editor.set(inFlight);
    this.editingScope.set(identity);
  }

  /** Opens a working copy of the baseline's description, on the shown editor unless that is mid-save for another
   * scope. The editor keeps the baseline until it closes, whatever a re-read brings (`bzh:frontend-edit-baseline`). */
  private openFresh(baseline: ScopeDescriptionBaseline): void {
    let editor = this.editor();
    if (editor.form().submitting()) editor = createScopeDescriptionEditor(this.injector);
    editor.refusal.clear();
    editor.baseline.set(baseline);
    editor.draft.set({ ...baseline.draft });
    editor.form().reset();
    this.editor.set(editor);
  }

  protected onEditCancel(): void {
    this.closeEditor();
  }

  protected async onSaveDescription(): Promise<void> {
    const identity = this.selectedIdentity();
    if (identity === null || !this.isEditing() || this.saving.has(identity)) return;
    const editor = this.editor();
    const baseline = editor.baseline();
    if (baseline === null) return;
    this.saving.set(identity, editor);
    const ok = await submitForm(
      editor.form,
      (draft) => this.scopeService.editDescription(baseline, draft),
      { refusalState: editor.refusal, isCurrent: () => this.editingScope() === identity },
    );
    this.saving.delete(identity);
    if (ok) this.closeEditor();
  }

  /** The scope and revision the open retire or enable confirmation acts on, captured as it opened. */
  private lifecycleCapture: { readonly scope: GardenRecordRef; readonly revision: number | null } | null = null;

  protected onConfirmOpened(): void {
    this.lifecycleCapture = scopeLifecycleCapture(this.selectedScope());
  }

  protected onRetireScope(): void {
    this.lifecycle(true, 'Retire failed.');
  }

  protected onEnableScope(): void {
    this.lifecycle(false, 'Enable failed.');
  }

  /** Sends the retire or enable against the revision its confirmation captured, and only while that scope is still the
   * one selected. */
  private lifecycle(retired: boolean, fallback: string): void {
    const capture = this.lifecycleCapture;
    if (capture === null || !this.isSelected(capture.scope)) return;
    this.scopeActionError.set(null);
    this.scopeLifecycleMutation.mutate(
      { scope: capture.scope, revision: capture.revision, retired },
      { onError: (error: unknown) => this.scopeActionError.set(errorMessage(error, fallback)) },
    );
  }
}
