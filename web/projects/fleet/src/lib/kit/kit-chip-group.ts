import { Listbox } from '@angular/aria/listbox';
import { afterRenderEffect, Directive, inject, input, output, untracked } from '@angular/core';

import { trackUserInput } from './user-input-window';

/**
 * Horizontal single-choice group for projected {@link KitChipOptionDirective}s.
 * `hasSelection` distinguishes a selected null option from no selection. Set
 * `selectionMode` to `explicit` while there is no selection, otherwise `follow`.
 * Give the host an accessible name with `aria-label` or `aria-labelledby`.
 *
 * The consumer's `value` stays authoritative: it is pushed into Aria whenever it changes, and only a
 * person's click or key press emits `valueChange` — Aria's own writes (its default state, pruning) never
 * do. A pick is snapped back to the consumer's value, so a pick the consumer did not adopt emits again on
 * the next press.
 */
@Directive({
  selector: '[fleetKitChipGroup]',
  hostDirectives: [{ directive: Listbox, inputs: ['disabled', 'orientation', 'selectionMode'] }],
})
export class KitChipGroup {
  readonly value = input<unknown>(null);
  readonly hasSelection = input(true);
  readonly valueChange = output<unknown>();

  private readonly listbox = inject(Listbox<unknown>);
  /** True from a click or key press on the group until Aria has published its selection. */
  private readonly userInput = trackUserInput();
  constructor() {
    afterRenderEffect({
      read: () => {
        const aria = this.listbox.value();
        untracked(() => this.onAriaValue(aria));
      },
    });

    afterRenderEffect({
      write: () => {
        const wanted = this.wanted();
        untracked(() => this.push(wanted));
      },
    });
  }

  private wanted(): unknown[] {
    return this.hasSelection() ? [this.value()] : [];
  }

  /** Push the consumer's value into Aria when it differs from what Aria holds. */
  private push(wanted: unknown[]): void {
    if (!sameValue(this.listbox.value(), wanted)) this.listbox.value.set(wanted);
  }

  private onAriaValue(aria: readonly unknown[]): void {
    if (!this.userInput()) return;
    const consumer = untracked(() => this.wanted());
    if (aria.length === 1 && !sameValue(aria, consumer)) this.valueChange.emit(aria[0]);
    // The consumer decides what is selected, so snap Aria back to its value.
    if (!sameValue(aria, consumer)) this.listbox.value.set(consumer);
  }
}

function sameValue(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && a[0] === b[0];
}
