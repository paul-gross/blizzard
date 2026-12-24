import { ChangeDetectionStrategy, Component, type TemplateRef, input, output, signal } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';
import { RouterLink } from '@angular/router';

import { FleetWhen } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitBadge,
  KitButton,
  KitErrorLine,
  type KitFact,
  KitFactList,
  KitField,
  KitForm,
  KitJoinPart,
  KitLink,
  KitRecordHead,
  KitSectionHead,
  KitSwatch,
  KitTextInput,
} from 'fleet/kit';
import { KitConfirmDialog, KitDialog } from 'fleet/kit/dialog';
import { AppLink } from 'fleet/shell';

import { lifecycleTone } from '../../core/lifecycle-tone';
import { recordCommands } from '../core/garden-record.domain';
import type { ScopeDescriptionDraft } from '../core/scope.domain';
import type { ScopeSweptVm } from './scope-list';
import type { ProjectMarker } from '../core/project-marker';

/** One routine related to the selected scope — `isDefault` marks whether this scope
 * is that routine's own default, `RelatedScopeVm`'s own shape (`routine-panel.ts`). */
export interface RelatedRoutineVm {
  /** The routine's handle — its link and test id key on it. */
  readonly slug: string;
  /** The routine's display name. */
  readonly name: string;
  readonly isDefault: boolean;
}

/** The selected scope's whole panel view model — plain data, `RoutinePanelVm`'s own
 * shape (`routine-panel.ts`). `relatedRoutines` is `null` until its own read resolves
 * (`RoutinePanelVm.trend`'s own nullable-secondary-read shape) — a section whose data
 * is still `null` is absent rather than rendering as settled-empty. */
export interface ScopePanelVm {
  readonly slug: string;
  readonly description: string;
  /** The scope's real, unoverridden lifecycle flag — which control renders
   * (Retire/Re-enable) stays keyed off this, never off {@link renderedRetired}
   * (`graph-detail-header.ts`'s own `retired`/`renderedRetired` split), so a
   * pending lifecycle mutation's own predicted outcome can never flip which verb the
   * next click would fire. */
  readonly retired: boolean;
  /** The lifecycle badge's rendered value — which may be a pending Retire/Enable's
   * predicted `retired` flag rather than the real {@link retired}
   * (`bzh:frontend-pending-override`). */
  readonly renderedRetired: boolean;
  /** Every routine linked to this scope, each marked whether it defaults here
   * — `null` while the relation read is still pending. */
  readonly relatedRoutines: readonly RelatedRoutineVm[] | null;
  /** When a run in the runs window last swept this scope — `null` while the runs read is pending. */
  readonly swept: ScopeSweptVm | null;
}

/**
 * The gardening scope panel's single-scope detail — a header reading the slug · its lifecycle, with
 * Edit and Retire (or Re-enable) at its right; the description and when the scope was last swept as a fact list; the
 * routines that tend it, each a link to that routine and marked whether it defaults here; and a callout for each other
 * project holding a scope of the same slug. Presentational only: it renders exactly the view model it is handed and
 * injects no query.
 *
 * Edit opens a dialog over the description on the form it is handed; Save emits a save, and the container closes the
 * dialog once the hub accepts it, or answers a refusal as errors on the form. Retire and re-enable confirm, then emit.
 */
@Component({
  selector: 'app-scope-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitSwatch, FleetWhen, FormField, KitAsyncState, KitBadge, KitButton, KitConfirmDialog, KitDialog, KitErrorLine, KitField, KitForm, KitFactList, KitJoinPart, KitRecordHead, KitSectionHead, KitTextInput, AppLink, RouterLink, KitLink],
  templateUrl: './scope-panel.html',
  styleUrl: './scope-panel.css',
})
export class FleetScopePanel {
  readonly vm = input<ScopePanelVm | null>(null);
  /** The record's project, marked on All with several projects; `null` otherwise. */
  readonly projectMarker = input<ProjectMarker | null>(null);
  readonly state = input.required<KitAsyncStateValue>();
  /** Whether the scope belongs to a project — the routines that tend it are read inside that project, so the section
   * shows only then. */
  readonly hasProject = input(false);
  readonly relatedRoutinesState = input<KitAsyncStateValue>('ready');

  /** The other projects holding a scope of the same slug — different records that share a name. */
  readonly sameSlugIn = input<readonly string[]>([]);
  /** The project a link to one of the scope's routines names: the scope's own on All, `null` under a lens, where the
   * lens is the project. */
  readonly recordProject = input<string | null>(null);

  /** Whether the current identity may author scopes (`routine:edit`) — withholds the
   * Edit and the retire/enable controls when `false`. */
  readonly canEdit = input(false);

  /** Whether the description can be edited: Edit is offered only when this and {@link canEdit} hold. */
  readonly canEditDescription = input(false);

  /** Set on a failed edit/retire/enable; rendered beside the controls that raise it. */
  readonly actionError = input<string | null>(null);

  /** Whether the edit-description mutation is in flight — disables the Save button. */
  readonly editPending = input(false);

  /** Whether the description’s edit dialog is open. */
  readonly editing = input(false);

  /** The description's draft; the container owns it, its rules, and a hub refusal, which arrive as errors on the tree. */
  readonly descriptionForm = input.required<FieldTree<ScopeDescriptionDraft>>();

  /** Whether the retire/enable mutation is in flight — disables both Re-enable and
   * Retire, since only one is ever shown for this scope's current lifecycle state. */
  readonly lifecyclePending = input(false);

  /** Edit pressed — the container opens the draft on the scope's description. */
  readonly editStart = output<void>();
  /** Cancel or Escape on the open dialog. */
  readonly editCancel = output<void>();
  /** Save pressed — the container validates and saves the draft. */
  readonly saveDescription = output<void>();
  /** A retire or enable confirmation opened: the container captures the revision it will act on. */
  readonly confirmOpened = output<void>();
  readonly retire = output<void>();
  readonly enable = output<void>();

  /** The lifecycle badge's tone, from the hub's one lifecycle owner. */
  protected readonly lifecycleTone = lifecycleTone;

  /** The link to the routine `slug` of this scope's project. */
  protected routineLink(slug: string): readonly string[] {
    return recordCommands('routines', { project: this.recordProject(), slug });
  }

  /** The record's facts — the description and the last sweep, each markup rendered from the view's own templates. */
  protected factRows(description: TemplateRef<unknown>, lastSwept: TemplateRef<unknown>): readonly KitFact[] {
    return [
      { label: 'Description', template: description, testid: 'gardening-scope-panel-description' },
      { label: 'Last swept', template: lastSwept, testid: 'gardening-scope-panel-last-swept' },
    ];
  }

  protected readonly pendingConfirm = signal<{
    readonly heading: string;
    readonly message: string;
    readonly confirmLabel: string;
    readonly variant: 'primary' | 'danger';
    readonly run: () => void;
  } | null>(null);

  /** Emits the save unless one is already in flight. */
  protected onSaveDescription(): void {
    if (!this.editPending()) this.saveDescription.emit();
  }

  /** The dialog's close is ignored while the save is in flight, so a refusal lands on the form still shown. */
  protected onEditClosed(): void {
    if (this.descriptionForm()().submitting()) return;
    this.editCancel.emit();
  }

  /** Open a confirmation, and emit `retire` once the operator confirms. */
  protected onRetire(): void {
    const slug = this.vm()?.slug;
    if (slug === undefined) return;
    this.confirmOpened.emit();
    this.pendingConfirm.set({
      heading: `Retire scope ${slug}`,
      message: `Retire scope ${slug}? It is removed from every picker; its findings stay live, queryable, and attributable.`,
      confirmLabel: 'Retire',
      variant: 'danger',
      run: () => this.retire.emit(),
    });
  }

  /** Open a confirmation, and emit `enable` once the operator confirms. */
  protected onEnable(): void {
    const slug = this.vm()?.slug;
    if (slug === undefined) return;
    this.confirmOpened.emit();
    this.pendingConfirm.set({
      heading: `Re-enable scope ${slug}`,
      message: `Re-enable scope ${slug}? It resumes appearing in every picker.`,
      confirmLabel: 'Re-enable',
      variant: 'primary',
      run: () => this.enable.emit(),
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
}
