import { ChangeDetectionStrategy, Component, computed, effect, inject, Injector, signal, untracked } from '@angular/core';
import { apply, form } from '@angular/forms/signals';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute } from '@angular/router';
import {
  FLEET_CLOCK,
  asyncStateOf,
  errorMessage,
  injectPendingMutationVariables,
  isPendingFor,
  restingAsyncState,
} from 'fleet/core';
import { createRefusalState, submitForm } from 'fleet/forms';
import { type KitAsyncStateValue } from 'fleet/kit';
import { FleetScopePanel, type RelatedRoutineVm, type ScopePanelVm } from './scope-panel';
import { relatedRoutineRows, sameSlugProjects, scopeBySlug, scopeOverrideRetired, scopePanelVm } from './gardening-scope-detail.model';
import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { type ScopeEditVars } from './scope-edit.mutations';
import { EMPTY_SCOPE_DESCRIPTION_DRAFT, type Scope, type ScopeDescriptionDraft, scopeDescriptionDraft } from '../core/scope.domain';
import { SCOPE_DESCRIPTION_RULES } from './scope.form';
import { injectScopeService } from './scope.service';
import { injectHubRoutinesAsScopeRoutinesQuery } from '../core/routines.query';
import { injectHubScopesQuery, injectHubScopeRoutinesQuery } from '../core/scopes.query';
import { injectLensedProject } from '../../core/lensed-project';
import { injectScopeLifecycleMutation, type ScopeLifecycleVars } from './scope-lifecycle.mutations';
import { editScopeMutationKey, scopeLifecycleMutationKey } from '../../core/mutation-keys';
import { map } from 'rxjs';
import { defaultRoutineWindow } from '../core/routine-window';
import { injectHubScopeSweepsQuery } from '../runs/garden-runs.query';
import { scopeSwept } from './gardening-scopes-page.model';
import { injectProjectFilter } from '../../core/project-filter';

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
 * Scopes are editable in place and retire/enable-able, gated on `graph:edit` (the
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
  private readonly route = inject(ActivatedRoute);

  private readonly routinesQuery = injectHubRoutinesAsScopeRoutinesQuery();
  private readonly scopesQuery = injectHubScopesQuery();
  private readonly tenantScopesQuery = injectHubScopesQuery({ tenantWide: true });
  private readonly project = injectLensedProject();
  protected readonly projectFilter = injectProjectFilter();
  private readonly window = defaultRoutineWindow(inject(FLEET_CLOCK)());
  /** The runs window's read, the list beside this pane's own — for when the selected scope was last swept. */
  private readonly runsQuery = injectHubScopeSweepsQuery(() => this.window.since);

  /** The project the scope belongs to, for the chip beside its slug. */
  protected readonly projectName = computed(() => this.project()?.name ?? null);

  /** The other projects holding a scope of the selected scope's slug. */
  protected readonly sameSlugIn = computed(() =>
    sameSlugProjects(this.selectedScope(), this.project()?.project_id ?? null, this.tenantScopesQuery.data() ?? []),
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

  /** The `scopeSlug` route param, or `null` on the bare child route. */
  private readonly scopeSlug = toSignal(this.route.paramMap.pipe(map((params) => params.get('scopeSlug'))), {
    initialValue: null,
  });

  private readonly selectedScope = computed<Scope | null>(() => scopeBySlug(this.scopeSlug(), this.scopes()));

  private readonly scopeRoutinesQuery = injectHubScopeRoutinesQuery(() => this.selectedScope()?.slug ?? null);

  /** Whether the current identity may author scopes (`graph:edit`, admin-tier — the
   * same permission the scope write routes require server-side); `null`/pending
   * resolves to `false`, `graph-detail.ts`'s own `canEdit`. */
  protected readonly canEditScopes = computed(() => hasPermission(this.meQuery.data(), 'graph:edit'));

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
      scopeSwept(this.selectedScope()?.slug ?? '', this.runsQuery.data(), this.window),
    ),
  );

  /** "Nothing selected" is its own rest state, branched before the read's own
   * pending/error/empty triad (`bzh:frontend-empty-state-gated`). */
  protected readonly scopePanelState = computed<KitAsyncStateValue>(() =>
    restingAsyncState(this.scopeSlug() === null, this.scopesQuery, this.selectedScope() === null),
  );

  /** Set on a failed edit/retire/enable; cleared at the start of the next attempt. */
  protected readonly scopeActionError = signal<string | null>(null);

  /** Whether a description edit is in flight for the selected scope, threaded to
   * {@link FleetScopePanel}'s Set button — scoped to the selected slug, since this
   * detail persists across a scope-to-scope nav. */
  protected readonly editPending = computed(() =>
    isPendingFor(this.pendingScopeEdits(), (v) => v.slug === this.selectedScope()?.slug),
  );

  /** Whether a retire/enable is in flight for the selected scope, threaded to
   * {@link FleetScopePanel}'s Re-enable/Retire buttons — only one of the two is ever
   * shown for the scope's current lifecycle state, so disabling both while either is
   * in flight is correct. */
  protected readonly lifecyclePending = computed(() =>
    isPendingFor(this.pendingScopeLifecycle(), (v) => v.slug === this.selectedScope()?.slug),
  );

  /** The slug of the scope whose description is open for editing — `null` while none is. */
  protected readonly editingSlug = signal<string | null>(null);

  protected readonly isEditing = computed(() => {
    const slug = this.editingSlug();
    return slug !== null && slug === this.selectedScope()?.slug;
  });

  private readonly injector = inject(Injector);
  /** One editor per scope opened, so a save still in flight holds only its own scope's form as submitting. */
  private readonly editors = new Map<string, ReturnType<GardeningScopeDetail['createDescriptionEditor']>>();
  /** The editor last opened; its tree is the one the panel renders. */
  protected readonly editor = signal(this.createDescriptionEditor());

  private createDescriptionEditor() {
    const draft = signal<ScopeDescriptionDraft>(EMPTY_SCOPE_DESCRIPTION_DRAFT);
    const refusal = createRefusalState<ScopeDescriptionDraft>();
    const tree = form(
      draft,
      (p) => {
        apply(p, SCOPE_DESCRIPTION_RULES);
        apply(p, refusal.schema);
      },
      { injector: this.injector },
    );
    return { draft, refusal, form: tree };
  }

  /** Picking another scope closes the editor and drops its draft, so coming back finds the saved description. */
  private readonly closeOnPick = effect(() => {
    const slug = this.selectedScope()?.slug ?? null;
    untracked(() => {
      if (this.editingSlug() !== null && this.editingSlug() !== slug) this.closeEditor();
    });
  });

  private closeEditor(): void {
    this.editingSlug.set(null);
    this.editor().refusal.clear();
    this.editor().draft.set(EMPTY_SCOPE_DESCRIPTION_DRAFT);
  }

  protected onEditStart(): void {
    const scope = this.selectedScope();
    if (scope === null) return;
    const editor = this.editors.get(scope.slug) ?? this.createDescriptionEditor();
    this.editors.set(scope.slug, editor);
    editor.refusal.clear();
    editor.draft.set(scopeDescriptionDraft(scope));
    editor.form().reset();
    this.editor.set(editor);
    this.editingSlug.set(scope.slug);
  }

  protected onEditCancel(): void {
    this.closeEditor();
  }

  protected async onSaveDescription(): Promise<void> {
    const slug = this.editingSlug();
    if (slug === null || this.scopeService.pending()) return;
    const { form: tree, refusal } = this.editor();
    const ok = await submitForm(
      tree,
      (draft) => this.scopeService.editDescription(slug, draft),
      { refusalState: refusal, isCurrent: () => this.editingSlug() === slug },
    );
    if (ok) this.closeEditor();
  }

  protected onRetireScope(slug: string): void {
    this.scopeActionError.set(null);
    this.scopeLifecycleMutation.mutate(
      { slug, retired: true },
      { onError: (error: unknown) => this.scopeActionError.set(errorMessage(error, 'Retire failed.')) },
    );
  }

  protected onEnableScope(slug: string): void {
    this.scopeActionError.set(null);
    this.scopeLifecycleMutation.mutate(
      { slug, retired: false },
      { onError: (error: unknown) => this.scopeActionError.set(errorMessage(error, 'Enable failed.')) },
    );
  }
}
