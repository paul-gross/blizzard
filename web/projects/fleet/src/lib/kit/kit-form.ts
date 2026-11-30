import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  output,
} from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import type { FieldTree } from '@angular/forms/signals';

import { KitButton } from './kit-button';
import { KIT_DIALOG_HOST } from './kit-dialog-host';
import { KitErrorLine } from './kit-error-line';
import { errorText } from './kit-field';

/**
 * A form's chrome: a native `<form novalidate>` projecting the field stack, the root field's own errors as the form
 * line, and the Save / Cancel action row — Save first on a page; inside a `KitDialog`, Cancel first and Save last,
 * right-aligned, so the tab order matches what is seen. An element marked `fleetKitFormActions` is projected into that
 * row, between the two; the form gives it no behavior, so its consumer owns its click, guards, disabled state and test id,
 * and it must not be a submit button. Save is the form's submit button and is disabled while the form is
 * submitting; the native `submit` is default-prevented and emitted once as `save`. This part never calls `submit()` —
 * the container answers `save` with `submitForm`.
 */
@Component({
  selector: 'fleet-kit-form',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitButton, KitErrorLine, NgTemplateOutlet],
  templateUrl: './kit-form.html',
  styleUrl: './kit-form.css',
})
export class KitForm {
  readonly form = input.required<FieldTree<unknown>>();
  readonly saveLabel = input('Save');
  readonly cancelLabel = input('Cancel');
  /** Holds Save off for a reason the form's own state does not carry (nothing changed yet, a file still being read). ORed with `submitting()`. */
  readonly saveDisabled = input(false);
  /** The prefix of the form's own test ids: `<testid>-save`, `<testid>-cancel`, and `<testid>-line`. */
  readonly testid = input('kit-form');

  readonly save = output<void>();
  // Named `cancel` as the forms spec declares; a view binds `(cancel)`, which on this component is this output.
  // eslint-disable-next-line @angular-eslint/no-output-native
  readonly cancel = output<void>();

  /** Whether the form sits in a dialog — read once, since a form never moves between hosts. */
  protected readonly inDialog = inject(KIT_DIALOG_HOST, { optional: true }) !== null;

  protected readonly submitting = computed(() => this.form()().submitting());

  /** The root's own errors, once the root is touched (self or any child touched). */
  protected readonly messages = computed(() => {
    const state = this.form()();
    return state.touched()
      ? state
          .errors()
          .map((error) => errorText(error))
          .filter((m) => m !== '')
      : [];
  });

  protected onSubmit(event: Event): void {
    event.preventDefault();
    this.save.emit();
  }
}
