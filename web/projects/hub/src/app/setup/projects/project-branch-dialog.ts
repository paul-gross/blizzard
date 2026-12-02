import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';
import { KitButton, KitField, KitForm, KitTextInput } from 'fleet/kit';
import { KitDialog } from 'fleet/kit/dialog';

import type { LinkBranchVm } from './projects.model';

/** Presentational branch editor. Saving and explicitly inheriting are separate container actions. */
@Component({
  selector: 'app-project-branch-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormField, KitButton, KitDialog, KitField, KitForm, KitTextInput],
  templateUrl: './project-branch-dialog.html',
  styleUrl: './project-branch-dialog.css',
})
export class ProjectBranchDialog {
  readonly heading = input.required<string>();
  /** The captured branch at opening, not a live read. */
  readonly branch = input.required<LinkBranchVm>();
  readonly form = input.required<FieldTree<unknown>>();
  readonly branchField = input.required<FieldTree<string>>();
  readonly testidPrefix = input.required<string>();

  readonly closed = output<void>();
  readonly submitted = output<void>();
  readonly inherit = output<void>();

  protected readonly submitting = computed(() => this.form()().submitting());
  protected readonly saveDisabled = computed(() => {
    const value = this.branchField()().value();
    return value === '' || value === this.branch().override;
  });
  protected readonly canInherit = computed(() => !this.submitting() && this.branch().override !== null);

  protected onSave(): void {
    if (!this.submitting() && !this.saveDisabled()) this.submitted.emit();
  }

  protected onInherit(): void {
    if (this.canInherit()) this.inherit.emit();
  }

  protected onClosed(): void {
    if (!this.submitting()) this.closed.emit();
  }
}
