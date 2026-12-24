import { ChangeDetectionStrategy, Component, computed, type TemplateRef, input, output, signal } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';
import { RouterLink } from '@angular/router';

import { compactRef, FleetWhen, type Urgency } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitBadge,
  KitButton,
  KitErrorLine,
  type KitFact,
  KitDividedItem,
  KitDividedList,
  KitDotJoin,
  KitFactList,
  KitJoinPart,
  KitField,
  KitForm,
  KitLink,
  KitPanel,
  KitPanelStack,
  KitProseBlock,
  KitRecordHead,
  KitRef,
  KitSectionHead,
  KitSwatch,
  KitTextInput,
} from 'fleet/kit';
import { KitConfirmDialog, KitDialog } from 'fleet/kit/dialog';
import { KitSelect } from 'fleet/kit/select';
import { AppLink } from 'fleet/shell';

import { lifecycleTone } from '../../core/lifecycle-tone';
import { defaultUrgencyName, urgencyOptions } from '../../core/urgency-options.model';
import { recordCommands } from '../core/garden-record.domain';
import type { RoutineEditDraft } from '../core/routine.domain';
import type { ProjectMarker } from '../core/project-marker';
import type { RevisionPin } from '../core/revision-pin.model';

/** The routine's own record — its graph alone is editable here. `RoutineView` also carries `routine_id`/`created_at`, neither
 * displayed here — identity is the list's own compact ref (`RoutineListRowVm`),
 * and `created_at` earns no row of its own on this record. */
export interface RoutineRecordVm {
  /** The routine's immutable handle — what `retire`/`enable` emit. */
  readonly slug: string;
  /** The routine's display name. */
  readonly name: string;
  readonly graphName: string;
  /** The effective graph mint's id the Graph fact links to — `null` while unresolved or with none. */
  readonly graphId: string | null;
  readonly defaultScopeSlug: string;
  /** The default model and effort as one fact, `opus · high`. */
  readonly modelEffort: string;
}

/** One of the routine's runs in the runs window, newest first. */
export interface RecentRunVm {
  readonly chunkId: string;
  readonly scopeSlug: string;
  readonly mode: string;
  /** How many findings the run's delivered sets added. */
  readonly findings: number;
  readonly mintedAt: string;
}

/** One node of the effective graph's strategy — read-only prose. */
export interface StrategyStepVm {
  readonly name: string;
  readonly prompt: string | null;
}

/** The inflow/outflow reading over the panel's window (AC 3) — `created` is inflow,
 * `outflow`/`withdrawn` the two exit roll-ups, `reopened` counted on its own. */
export interface TrendSummaryVm {
  readonly created: number;
  readonly outflow: number;
  readonly withdrawn: number;
  readonly reopened: number;
}

/** One measurement inside the panel's window — opaque text, rendered as text,
 * never parsed or plotted. */
export interface MeasurementReadingVm {
  readonly scopeSlug: string;
  readonly producedAt: string;
  readonly measurement: string;
}

/** One row of the last-swept table — `producedAt`/`findingSetId` are `null`
 * for a scope this routine has never swept, rendered as "never". */
export interface LastSweptRowVm {
  readonly scopeSlug: string;
  readonly findingSetId: string | null;
  readonly producedAt: string | null;
  /** The revision each repository was swept at; empty when the sweep pinned none. */
  readonly revisions: readonly RevisionPin[];
}

/** One scope related to the selected routine — `isDefault` marks whether this scope
 * is the routine's own default, `RelatedRoutineVm`'s own shape (`scope-panel.ts`). */
export interface RelatedScopeVm {
  readonly slug: string;
  readonly isDefault: boolean;
}

/** One chore keeping the routine — the cadence it sits on, linked to that cadence's detail by slug, its key, and the
 * cadence's next moment (`null` when the cadence has none ahead). */
export interface KeptByVm {
  readonly cadenceSlug: string;
  readonly cadenceName: string;
  readonly choreKey: string;
  readonly nextMoment: string | null;
}

/** The selected routine's whole panel view model — plain data, no
 * query or wire type, so the presentational component and its spec never see one.
 * `blockedReason` alone carries blocked-ness: a non-`null` reason means blocked, so
 * there is no separate `blocked` flag that could disagree with it. */
export interface RoutinePanelVm {
  readonly record: RoutineRecordVm;
  readonly blockedReason: string | null;
  readonly strategy: readonly StrategyStepVm[];
  readonly trend: TrendSummaryVm | null;
  readonly measurements: readonly MeasurementReadingVm[];
  readonly lastSwept: readonly LastSweptRowVm[];
  readonly windowLabel: string;
  /** Every scope linked to this routine, each marked whether it is the routine's
   * own default — `null` while the relation read is still pending, `trend`'s
   * own nullable-secondary-read shape. */
  readonly relatedScopes: readonly RelatedScopeVm[] | null;
  /** The routine's real, unoverridden lifecycle flag — which control
   * renders (Retire/Re-enable) stays keyed off this, never off {@link
   * renderedRetired} (`ScopePanelVm.retired`'s own shape), so a pending lifecycle
   * mutation's own predicted outcome can never flip which verb the next click would
   * fire. */
  readonly retired: boolean;
  /** The lifecycle badge's rendered value, and what hides the Run action, merged with
   * any currently pending Retire/Enable's own predicted outcome
   * (`bzh:frontend-pending-override`, `ScopePanelVm.renderedRetired`'s own shape). */
  readonly renderedRetired: boolean;
  /** The routine's runs in the runs window, newest first — `null` while the runs read is pending. */
  readonly recentRuns: readonly RecentRunVm[] | null;
  /** The recent-runs section's own async state, gated on the runs read (`bzh:frontend-empty-state-gated`). */
  readonly recentRunsState: KitAsyncStateValue;
  /** The measurement section's own async state, gated on the sweeps read (`bzh:frontend-empty-state-gated`). */
  readonly measurementsState: KitAsyncStateValue;
  /** The chores keeping this routine — `null` while no routine is selected. */
  readonly keptBy: readonly KeptByVm[] | null;
  /** The Kept by fact's own async state, gated on the routine read (`bzh:frontend-empty-state-gated`); `'empty'`
   * says no cadence keeps the routine. */
  readonly keptByState: KitAsyncStateValue;
}

/**
 * The gardening routine panel's single-routine detail, as three stacked
 * `fleet-kit-panel`s (`blizzard-product:/delivered/garden/user-interface.md` §Declaring
 * and running a routine): **Routine** — what the routine *is*: a header holding its
 * name · lifecycle with Run…, Edit and Retire at the right, its record as a
 * fact list, and its recent runs in the runs window; **Activity** — what it *has done*, the inflow/outflow trend,
 * measurements, and last-swept table, all runtime observations rather than routine
 * definition; and **Strategy** — the effective graph's read-only prompts.
 * Presentational only: it renders exactly the view model it is handed and injects no
 * query.
 *
 * The Routine panel is the one that always renders: it wraps its own body in
 * `fleet-kit-async-state`, so the loading/error/rest states read as a panel awaiting
 * a selection rather than a bare line of text. Activity and Strategy have nothing to
 * say without a `vm()` and are absent until there is one.
 *
 * Also the panel's own Run trigger: a `run` output, emitted only while `blockedReason`
 * is unset and the routine is not (rendered-)retired. The container decides what
 * running the selected routine then does — this component still injects nothing. Only
 * that action is gated on blocked-ness/retirement: a routine's strategy is part of its
 * definition, so the Strategy panel reads the same whether or not a run is currently
 * offered.
 *
 * Edit opens a dialog over the graph and default urgency. Presentational: it renders the field tree the container
 * hands in, and Save and Cancel are the container's to answer.
 *
 * Retire/enable confirm before emitting — `FleetScopePanel`'s own confirm-then-emit
 * pattern.
 */
@Component({
  selector: 'app-routine-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitSwatch, KitAsyncState, FleetWhen, KitBadge, KitButton, FormField, KitConfirmDialog, KitDialog, KitErrorLine, KitFactList, KitField, KitForm, KitDividedItem, KitDividedList, KitDotJoin, KitJoinPart, KitPanel, KitPanelStack, KitProseBlock, KitRecordHead, KitSectionHead, KitSelect, KitTextInput, AppLink, RouterLink, KitRef, KitLink],
  templateUrl: './routine-panel.html',
  styleUrl: './routine-panel.css',
})
export class FleetRoutinePanel {
  readonly urgencies = input<readonly Urgency[]>([]);
  readonly defaultUrgency = input<string | null>(null);
  /** The Edit dialog's field tree while it is open, `null` otherwise. */
  readonly editForm = input<FieldTree<RoutineEditDraft> | null>(null);
  /** Whether the routine offers an edit — withheld when it has no revision to guard one with. */
  readonly editable = input(false);
  /** Edit pressed: the container captures the baseline and hands back {@link editForm}. */
  readonly startEdit = output<void>();
  readonly saveEdit = output<void>();
  readonly cancelEdit = output<void>();
  /** A retire or enable confirmation opened: the container captures the revision it will act on. */
  readonly confirmOpened = output<void>();
  protected readonly urgencyOptions = computed(() =>
    urgencyOptions(this.urgencies(), {
      key: 'slug',
      retired: { current: this.defaultUrgency() },
      inherit: { label: 'Tenant default', name: defaultUrgencyName(this.urgencies()) },
    }));
  protected urgencyLabel(): string {
    const id = this.defaultUrgency() ?? '';
    const value = this.urgencies().find((u) => u.id === id)?.slug ?? id;
    return this.urgencyOptions().find((o) => o.value === value)?.label ?? value;
  }

  readonly vm = input<RoutinePanelVm | null>(null);
  /** The record's project, marked on All with several projects; `null` otherwise. */
  readonly projectMarker = input<ProjectMarker | null>(null);
  readonly state = input.required<KitAsyncStateValue>();
  readonly relatedScopesState = input<KitAsyncStateValue>('ready');
  /** The project a link to one of the routine's cadences names: the routine's own on All, `null` under a lens, where
   * the lens is the project. */
  readonly recordProject = input<string | null>(null);


  /** Whether the current identity may edit or retire/enable this routine (`routine:edit`) —
   * withholds Edit and the lifecycle controls when `false`, `FleetScopePanel.canEdit`'s own
   * shape. */
  readonly canEdit = input(false);

  /** Set on a failed edit/retire/enable; rendered beside the controls that raise it. */
  readonly actionError = input<string | null>(null);

  /** Whether the retire/enable mutation is in flight — disables both Re-enable and
   * Retire, since only one is ever shown for this routine's current lifecycle
   * state. */
  readonly lifecyclePending = input(false);

  readonly run = output<void>();
  readonly retire = output<string>();
  readonly enable = output<string>();

  /** The lifecycle badge's tone, from the hub's one lifecycle owner. */
  protected readonly lifecycleTone = lifecycleTone;

  /** The link to the cadence `slug` of this routine's project. */
  protected cadenceLink(slug: string): readonly string[] {
    return recordCommands('cadences', { project: this.recordProject(), slug });
  }

  protected readonly pendingConfirm = signal<{
    readonly heading: string;
    readonly message: string;
    readonly confirmLabel: string;
    readonly variant: 'primary' | 'danger';
    readonly run: () => void;
  } | null>(null);

  /** The record as an aligned fact grid (`fleet-kit-fact-list`, `KitFact`'s own
   * shape) — a method, not a stored computed, since it depends on the selected
   * routine's record and on the view's own templates for the rows whose value is
   * markup. Kept by names the cadence chores that keep the routine. */
  protected recordRows(
    panel: RoutinePanelVm,
    graph: TemplateRef<unknown>,
    keptBy: TemplateRef<unknown>,
  ): readonly KitFact[] {
    return [
      { label: 'Graph', template: graph, testid: 'gardening-routine-fact-graph' },
      { label: 'Default urgency', value: this.urgencyLabel(), testid: 'gardening-routine-urgency' },
      { label: 'Default scope', value: panel.record.defaultScopeSlug, testid: 'gardening-routine-fact-scope' },
      { label: 'Model · effort', value: panel.record.modelEffort, testid: 'gardening-routine-fact-model' },
      { label: 'Kept by', template: keptBy, testid: 'gardening-routine-fact-kept-by' },
    ];
  }

  protected readonly compactRef = compactRef;

  /** The trend's four counts as an aligned fact grid — `recordRows`' own shape. */
  protected trendRows(trend: TrendSummaryVm): readonly KitFact[] {
    return [
      { label: 'created', value: String(trend.created) },
      { label: 'outflow', value: String(trend.outflow) },
      { label: 'withdrawn', value: String(trend.withdrawn) },
      { label: 'reopened', value: String(trend.reopened) },
    ];
  }

  /** Open a confirmation before emitting `retire` once the operator confirms. */
  protected onRetire(): void {
    const record = this.vm()?.record;
    if (record === undefined) return;
    const { slug, name } = record;
    this.confirmOpened.emit();
    this.pendingConfirm.set({
      heading: `Retire routine ${name}`,
      message: `Retire routine ${name}? It stops offering a run; its runs, findings, proposals, and closures stay live, queryable, and attributable.`,
      confirmLabel: 'Retire',
      variant: 'danger',
      run: () => this.retire.emit(slug),
    });
  }

  /** Open a confirmation before emitting `enable` once the operator confirms. */
  protected onEnable(): void {
    const record = this.vm()?.record;
    if (record === undefined) return;
    const { slug, name } = record;
    this.confirmOpened.emit();
    this.pendingConfirm.set({
      heading: `Re-enable routine ${name}`,
      message: `Re-enable routine ${name}? It resumes offering a run.`,
      confirmLabel: 'Re-enable',
      variant: 'primary',
      run: () => this.enable.emit(slug),
    });
  }

  protected onConfirmed(): void {
    const pending = this.pendingConfirm();
    this.pendingConfirm.set(null);
    pending?.run();
  }

  protected onCancelled(): void {
    this.pendingConfirm.set(null);
  }

  /** The dialog's close is ignored while the save is in flight, so a refusal lands on the form still shown. */
  protected onEditClosed(): void {
    if (this.editForm()?.().submitting()) return;
    this.cancelEdit.emit();
  }
}
