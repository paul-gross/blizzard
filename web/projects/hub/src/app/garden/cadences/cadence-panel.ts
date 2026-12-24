import { ChangeDetectionStrategy, Component, type TemplateRef, input, output, signal } from '@angular/core';
import type { FieldTree } from '@angular/forms/signals';
import { RouterLink } from '@angular/router';

import { compactRef, FleetWhen, type Urgency } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitBadge,
  KitButton,
  KitErrorLine,
  type KitFact,
  KitFactList,
  KitDividedItem,
  KitDividedList,
  KitDotJoin,
  KitJoinPart,
  KitLink,
  KitPanel,
  KitPanelStack,
  KitRecordHead,
  KitRef,
  KitSectionHead,
  KitSwatch,
  type Tone,
} from 'fleet/kit';
import type { ComboOption } from 'fleet/kit/combobox';
import { KitConfirmDialog, KitDialog } from 'fleet/kit/dialog';
import { AppLink } from 'fleet/shell';

import { lifecycleTone } from '../../core/lifecycle-tone';
import type { CadenceDraft, ChoreDraft } from '../core/cadence.domain';
import { recordCommands } from '../core/garden-record.domain';
import { FleetCadenceForm } from './cadence-form';
import { FleetChoreForm } from './chore-form';
import type { ProjectMarker } from '../core/project-marker';

/** One thing stopping the cadence's errands: the chore (`null` for the whole cadence), the scope, and why. */
export interface AttentionVm {
  readonly chore: string | null;
  readonly scope: string | null;
  readonly reason: string;
}

/** One errand in a chore's table. */
export interface ErrandRowVm {
  readonly scope: string;
  readonly label: string;
  readonly tone: Tone;
  /** The chunk holding the last run's work, linked to its run detail — `null` with no last run or none resolved. */
  readonly lastRunChunkId: string | null;
  /** When the last run was scheduled, `null` with none. */
  readonly lastRunAt: string | null;
  /** When the errand is next due, `null` while running or stopped. */
  readonly dueAt: string | null;
  /** Why attention stops it, empty when nothing does. */
  readonly attention: string;
}

/** One chore of the cadence, with its errands and read state. */
export interface ChorePanelVm {
  readonly id: string;
  readonly key: string;
  readonly routine: string;
  /** Whether the chore runs over every linked scope — otherwise its errand table lists the scopes. */
  readonly allScopes: boolean;
  readonly mode: string;
  readonly promote: boolean;
  readonly note: string | null;
  /** The mode the chore holds, as the hub spelled it — offered by its edit form even when this build does not know it. */
  readonly heldMode: string;
  readonly errands: readonly ErrandRowVm[];
  readonly errandsState: KitAsyncStateValue;
}

/** One upcoming moment: its instant and that instant as full local text. */
export interface MomentVm {
  readonly iso: string;
  readonly text: string;
}

/** The selected cadence's whole panel view model. */
export interface CadencePanelVm {
  readonly cadenceId: string;
  readonly slug: string;
  readonly name: string;
  /** The revision every edit is sent against. */
  readonly revision: number;
  /** The real lifecycle flag — which of Retire and Re-enable shows keys off it, never off {@link renderedRetired}. */
  readonly retired: boolean;
  /** The lifecycle badge's value — a pending retire or enable's predicted flag while one is in flight. */
  readonly renderedRetired: boolean;
  readonly rhythm: string;
  /** The next moment the schedule fires — `null` with no schedule or when retired. */
  readonly nextMoment: MomentVm | null;
  readonly attention: readonly AttentionVm[];
  readonly chores: readonly ChorePanelVm[];
}

/** The chore form the panel renders: the key of the chore it edits, as served, its tree, and the scopes it offers and where they stand. */
export interface ChoreFormVm {
  readonly key: string;
  readonly form: FieldTree<ChoreDraft>;
  readonly scopeOptions: readonly string[];
  readonly scopesState: KitAsyncStateValue;
}

/**
 * The gardening cadence panel — a header with the cadence's name, slug and lifecycle, and Edit and Retire (or
 * Re-enable) at its right; its rhythm and next moment; what stops its errands; and each chore with its errands
 * over each scope and each chore editable and removable. Presentational: it renders the
 * view model it is handed and emits each gesture; the caller sends it.
 *
 * The cadence edit and a chore edit are its container's: the panel renders the edit form in a dialog exactly while it is
 * handed {@link editForm}, a chore form in a dialog exactly while it is handed {@link choreForm}, and the remove confirm exactly
 * while it is handed {@link removing}, so a refresh of the read never closes one and a refused save leaves it open
 * beside its error.
 */
@Component({
  selector: 'app-cadence-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    KitSwatch,
    FleetCadenceForm,
    FleetChoreForm,
    FleetWhen,
    KitAsyncState,
    KitBadge,
    KitButton,
    KitConfirmDialog,
    KitDialog,
    KitErrorLine,
    KitFactList,
    KitDividedItem,
    KitDividedList,
    KitDotJoin,
    KitJoinPart,
    KitPanel,
    KitPanelStack,
    KitRecordHead,
    KitSectionHead,
    AppLink,
    RouterLink,
    KitRef,
    KitLink,
  ],
  templateUrl: './cadence-panel.html',
  styleUrl: './cadence-panel.css',
})
export class FleetCadencePanel {
  readonly urgencies = input<readonly Urgency[]>([]);
  readonly vm = input<CadencePanelVm | null>(null);
  /** The record's project, marked on All with several projects; `null` otherwise. */
  readonly projectMarker = input<ProjectMarker | null>(null);
  readonly state = input.required<KitAsyncStateValue>();

  /** Whether the current identity may author cadences (`cadence:edit`); withholds every control when `false`. */
  readonly canEdit = input(false);
  /** The project a link to one of the cadence's routines names: the cadence's own on All, `null` under a lens, where
   * the lens is the project. */
  readonly recordProject = input<string | null>(null);
  /** The cadence edit's field tree while an edit is under way, `null` otherwise. */
  readonly editForm = input<FieldTree<CadenceDraft> | null>(null);
  /** The zones the edit form's Zone field offers. */
  readonly zones = input<readonly ComboOption[]>([]);
  /** The chore edit under way, `null` otherwise. */
  readonly choreForm = input<ChoreFormVm | null>(null);
  /** The key of the chore whose removal awaits confirmation, `null` otherwise. */
  readonly removing = input<string | null>(null);
  /** Set on a failed retire, enable, or chore removal; rendered beside the controls that raise it. */
  readonly actionError = input<string | null>(null);
  /** Whether an edit of this cadence is in flight — disables every save and remove. */
  readonly editPending = input(false);
  /** Whether a retire or enable of this cadence is in flight. */
  readonly lifecyclePending = input(false);

  /** Edit pressed: the container captures the baseline and hands back {@link editForm}. */
  readonly startEdit = output<void>();
  readonly saveEdit = output<void>();
  readonly cancelEdit = output<void>();
  readonly startEditChore = output<string>();
  readonly saveChore = output<void>();
  readonly cancelChore = output<void>();
  readonly startRemoveChore = output<string>();
  readonly confirmRemoveChore = output<void>();
  readonly cancelRemoveChore = output<void>();
  /** A retire or enable confirmation opened: the container captures the revision it will act on. */
  readonly confirmOpened = output<void>();
  readonly retire = output<void>();
  readonly enable = output<void>();

  protected readonly compactRef = compactRef;

  /** The link to the routine `slug` of this cadence's project. */
  protected routineLink(slug: string): readonly string[] {
    return recordCommands('routines', { project: this.recordProject(), slug });
  }
  protected readonly lifecycleTone = lifecycleTone;

  protected readonly pendingConfirm = signal<{
    readonly heading: string;
    readonly message: string;
    readonly confirmLabel: string;
    readonly variant: 'primary' | 'danger';
    readonly run: () => void;
  } | null>(null);

  /** The record's facts — its rhythm and its next moment. */
  protected factRows(moments: TemplateRef<unknown>, rhythm: string): readonly KitFact[] {
    return [
      { label: 'Rhythm', value: rhythm, testid: 'gardening-cadence-panel-rhythm' },
      { label: 'Next', template: moments, testid: 'gardening-cadence-panel-next' },
    ];
  }

  protected onRetire(panel: CadencePanelVm): void {
    this.confirmOpened.emit();
    this.confirm({
      heading: `Retire cadence ${panel.slug}`,
      message: `Retire cadence ${panel.slug}? It mints nothing until it is re-enabled, and its errands all stop.`,
      confirmLabel: 'Retire',
      variant: 'danger',
      run: () => this.retire.emit(),
    });
  }

  protected onEnable(panel: CadencePanelVm): void {
    this.confirmOpened.emit();
    this.confirm({
      heading: `Re-enable cadence ${panel.slug}`,
      message: `Re-enable cadence ${panel.slug}? Its errands come due on its rhythm again.`,
      confirmLabel: 'Re-enable',
      variant: 'primary',
      run: () => this.enable.emit(),
    });
  }

  private confirm(prompt: NonNullable<ReturnType<typeof this.pendingConfirm>>): void {
    this.pendingConfirm.set(prompt);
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

  /** The chore dialog's close is ignored while its save is in flight. */
  protected onChoreClosed(): void {
    if (this.choreForm()?.form().submitting()) return;
    this.cancelChore.emit();
  }

  /** The panel's removal prompt for the chore keyed `key`. */
  protected removeMessage(panel: CadencePanelVm, key: string): string {
    return `Remove chore ${key} from cadence ${panel.slug}? Its errands go with it; the runs it minted stay.`;
  }
}
