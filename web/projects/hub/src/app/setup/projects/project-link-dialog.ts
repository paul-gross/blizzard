import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';
import { KitAsyncState, type KitAsyncStateValue, KitField, KitForm } from 'fleet/kit';
import { KitDialog } from 'fleet/kit/dialog';
import { KitSelect } from 'fleet/kit/select';

import type { LinkChoiceVm } from './projects.model';

/** Presentational link chooser; its container owns the form, initial choice and submission. */
@Component({
  selector: 'app-project-link-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormField, KitAsyncState, KitDialog, KitField, KitForm, KitSelect],
  templateUrl: './project-link-dialog.html',
  styleUrl: './project-link-dialog.css',
})
export class ProjectLinkDialog {
  readonly heading = input.required<string>();
  readonly fieldLabel = input.required<string>();
  /** Whether its links and catalogue reads have answered, and with anything to offer. */
  readonly state = input.required<KitAsyncStateValue>();
  readonly choices = input.required<readonly LinkChoiceVm[]>();
  readonly note = input.required<string>();
  readonly noneText = input.required<string>();
  readonly form = input.required<FieldTree<unknown>>();
  readonly choiceField = input.required<FieldTree<string>>();
  readonly testidPrefix = input.required<string>();

  readonly closed = output<void>();
  readonly submitted = output<void>();

  protected readonly submitting = computed(() => this.form()().submitting());
  protected readonly saveDisabled = computed(() => this.state() !== 'ready' || this.choiceField()().value() === '');

  protected onSubmit(): void {
    if (!this.submitting() && !this.saveDisabled()) this.submitted.emit();
  }

  protected onClosed(): void {
    if (!this.submitting()) this.closed.emit();
  }
}
