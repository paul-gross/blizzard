import { Listbox, Option } from '@angular/aria/listbox';
import { CdkConnectedOverlay, CdkOverlayOrigin } from '@angular/cdk/overlay';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  ElementRef,
  Injector,
  afterNextRender,
  computed,
  inject,
  input,
  model,
  output,
  signal,
  viewChild,
} from '@angular/core';
import type { FormValueControl } from '@angular/forms/signals';

import { isTypingAhead } from './aria-typeahead';
import { focusLeft } from './focus-leave';
import type { KitChipOption } from './kit-chips';
import { KIT_FIELD_LABEL } from './kit-field-label';
import { KitSwatch } from './kit-swatch';

/** A {@link KitSelect} option: a {@link KitChipOption} plus an optional swatch, drawn in the open list and, while chosen, on the trigger. */
export interface KitSelectOption extends KitChipOption {
  /** The palette name or `#rrggbb` color of the option's swatch; `undefined` draws none. */
  readonly swatchColor?: string;
  /** The swatch's accessible name and tooltip (the project's name). */
  readonly swatchLabel?: string;
}

/**
 * A single-select dropdown — the control shape for an **open vocabulary**, a
 * value list that grows with data (every routine, scope, or class the fleet
 * has ever named), where a row of {@link KitChips} pills would wrap without
 * bound. `KitChips` stays the choice for a small closed set or a toggle.
 *
 * Takes the same {@link KitChipOption} list as `KitChips`, over one `value` model: `[value]`/`(valueChange)`, or a
 * `[formField]`. `valueChange` fires only when the value changes, so re-picking the current option just closes the
 * popup. A value matching no option shows as raw text; `''` matching none is "nothing selected".
 *
 * Built on `@angular/aria/listbox` (option semantics, roving focus, arrow-key navigation, typeahead) and
 * `@angular/cdk/overlay` (the popup). The trigger is a button carrying
 * `aria-haspopup`/`aria-expanded`/`aria-controls`; opening moves focus into the listbox with the current value active,
 * and `Escape`, a backdrop click, a pick, or `Tab` closes it and returns focus to the trigger — from which `Tab` then
 * moves on as it would have.
 *
 * The control is named by `label` or `ariaLabel`, else by the surrounding `fleet-kit-field`'s label; the trigger's
 * name carries the current selection either way.
 */
@Component({
  selector: 'fleet-kit-select',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkConnectedOverlay, CdkOverlayOrigin, Listbox, Option, KitSwatch],
  host: { '[class.large]': "size() === 'large'", '(focusout)': 'onFocusOut($event)' },
  templateUrl: './kit-select.html',
  styleUrl: './kit-select.css',
})
export class KitSelect implements FormValueControl<string> {
  private readonly injector = inject(Injector);
  private readonly changeDetector = inject(ChangeDetectorRef);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly fieldLabel = inject(KIT_FIELD_LABEL, { optional: true });

  /** The selected option's `value`. */
  readonly value = model('');

  /** Emits on focus leaving the trigger and its popup together, so a bound field becomes touched. */
  readonly touch = output<void>();

  readonly options = input.required<readonly KitSelectOption[]>();
  readonly disabled = input(false);

  /** `large` sizes the trigger up to sit beside body prose: a fixed 37px height, filling the host, with the value and
   * caret spread to its ends. */
  readonly size = input<'default' | 'large'>('default');

  /** Wrap popup labels and keep the wider popup in the viewport, for values that must remain readable in full. */
  readonly wrapOptions = input(false);

  /** Names the listbox, and the trigger (with the selection) when no {@link label} is set. */
  readonly ariaLabel = input<string | null>(null);

  /** A muted prefix inside the trigger, folded into its accessible name. */
  readonly label = input<string | null>(null);

  /** The trigger button's `data-testid`, or `null` for none. */
  readonly testid = input<string | null>(null);

  protected readonly open = signal(false);
  protected readonly listboxId = `fleet-kit-select-${nextId++}`;
  protected readonly triggerId = `${this.listboxId}-trigger`;

  private readonly trigger = viewChild<ElementRef<HTMLButtonElement>>('triggerEl');

  private readonly selectedOption = computed(() => this.options().find((o) => o.value === this.value()));
  /** The matched option's label, else the raw value (a stale URL value matches no option). */
  protected readonly selectedLabel = computed(() => this.selectedOption()?.label ?? this.value());
  /** The chosen option's swatch colour and label, when it carries one. */
  protected readonly selectedSwatch = computed(() => {
    const option = this.selectedOption();
    return option?.swatchColor ? { color: option.swatchColor, label: option.swatchLabel ?? null } : null;
  });
  /** The name the caller gave: the `label` prefix, else `ariaLabel`. */
  private readonly explicitName = computed(() => this.label() || this.ariaLabel() || null);
  /** The current selection as spoken, then its swatch label — the name overrides the trigger's content, so the swatch
   * is never heard unless it is named here. Empty with nothing selected. */
  private readonly spokenSelection = computed(() => {
    const selected = this.selectedLabel();
    const swatchLabel = this.selectedSwatch()?.label;
    return selected && swatchLabel ? `${selected} (${swatchLabel})` : selected;
  });
  /** The trigger's `aria-label`: the explicit name and the selection, else the selection alone — which the field label
   * then precedes through {@link triggerLabelledBy}. */
  protected readonly triggerName = computed(() => {
    const name = this.explicitName();
    const selected = this.spokenSelection();
    if (!name) return selected || null;
    return selected ? `${name}: ${selected}` : name;
  });
  /** The field label, followed by the trigger itself while it has a selection to speak. */
  protected readonly triggerLabelledBy = computed(() => {
    if (this.explicitName() || !this.fieldLabel) return null;
    return this.spokenSelection() ? `${this.fieldLabel.labelId} ${this.triggerId}` : this.fieldLabel.labelId;
  });
  /** The listbox's `aria-label`: the explicit name, else, outside a field, the selection. */
  protected readonly listboxName = computed(
    () => this.ariaLabel() || this.label() || (this.fieldLabel ? null : this.spokenSelection() || null),
  );
  protected readonly listboxLabelledBy = computed(() =>
    this.explicitName() ? null : (this.fieldLabel?.labelId ?? null),
  );
  /** The listbox selection: the value, only while it is among the options (the listbox drops any other). */
  protected readonly selection = computed(() => (this.selectedOption() ? [this.value()] : []));

  /** Focuses the trigger button. */
  focus(options?: FocusOptions): void {
    this.trigger()?.nativeElement.focus(options);
  }

  /** Bound on the host for the trigger and on the popup, which renders in an overlay outside the host. While the popup
   * is open, a `focusout` naming no next target (a backdrop press) is not a leave. */
  protected onFocusOut(event: FocusEvent): void {
    if (this.open() && !event.relatedTarget) return;
    if (focusLeft(event, this.host.nativeElement, document.getElementById(this.listboxId))) this.touch.emit();
  }

  protected toggle(): void {
    if (this.disabled()) return;
    this.setOpen(!this.open());
  }

  private setOpen(next: boolean): void {
    if (this.open() === next) return;
    this.open.set(next);
  }

  /** Focus the option carrying the current value (or the first) once the popup renders. */
  protected focusActive(): void {
    afterNextRender(
      () => {
        const popup = document.getElementById(this.listboxId);
        if (!popup) return;
        const target =
          popup.querySelector<HTMLElement>('[role="option"][aria-selected="true"]:not([aria-disabled="true"])') ??
          popup.querySelector<HTMLElement>('[role="option"]:not([aria-disabled="true"])');
        target?.focus();
      },
      { injector: this.injector },
    );
  }

  /*
   * A pick is committed at the listbox, whose listeners run after the Aria listbox has handled the event: closing from
   * an option's own handler would let Aria then focus that option and drop focus to the body. The picked option is the
   * one the event targets, never Aria's value, which a re-pick of the current option empties.
   */
  protected onListClick(event: MouseEvent): void {
    this.pickTargeted(event);
  }

  protected onListKeydown(event: KeyboardEvent, listbox: Listbox<string>): void {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === 'Tab') {
      this.close();
      // The popup leaves the DOM now, before the browser moves focus, so that Tab cannot land back in it.
      this.changeDetector.detectChanges();
      return;
    }
    if (event.repeat || event.shiftKey) return;
    // A space typed while a type-ahead search runs belongs to the search.
    if (event.key === 'Enter' || (event.key === ' ' && !isTypingAhead(listbox))) {
      event.preventDefault();
      this.pickTargeted(event);
    }
  }

  private pickTargeted(event: Event): void {
    const value = (event.target as Element).closest<HTMLElement>('[role="option"]')?.dataset['value'];
    const option = this.options().find((o) => o.value === value);
    if (!option || option.disabled || this.disabled()) return;
    this.value.set(option.value);
    this.close();
  }

  protected close(): void {
    if (!this.open()) return;
    this.setOpen(false);
    this.trigger()?.nativeElement.focus();
  }
}

let nextId = 0;
