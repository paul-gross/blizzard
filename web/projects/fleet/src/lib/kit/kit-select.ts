import { CdkConnectedOverlay, CdkOverlayOrigin } from '@angular/cdk/overlay';
import { CdkListbox, CdkOption } from '@angular/cdk/listbox';
import {
  ChangeDetectionStrategy,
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

import { FORM_FIELD, type FormValueControl } from '@angular/forms/signals';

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
 * Takes the same {@link KitChipOption} list and emits `(choose)` with the same
 * value as `KitChips`, so a call site swaps only the element name. Like
 * `KitChips`, `(choose)` fires on **every** pick, re-picking the current option
 * included: the CDK listbox emits its own value change only when the selection
 * moved, so the pick is hooked at the option's click and Enter/Space instead.
 *
 * Built on `@angular/cdk/listbox` (option semantics, roving focus, arrow-key
 * navigation, typeahead) and `@angular/cdk/overlay` (the popup). The trigger
 * is a button carrying `aria-haspopup`/`aria-expanded`/`aria-controls`; opening
 * moves focus into the listbox with the current value active, and `Escape`, a
 * backdrop click, or a pick closes it and returns focus to the trigger.
 *
 * The control is named by `label` or `ariaLabel`, else by the surrounding `fleet-kit-field`'s label; the trigger's
 * name carries the current selection either way.
 */
@Component({
  selector: 'fleet-kit-select',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkConnectedOverlay, CdkOverlayOrigin, CdkListbox, CdkOption, KitSwatch],
  host: { '[class.large]': "size() === 'large'", '(focusout)': 'onFocusOut($event)' },
  templateUrl: './kit-select.html',
  styleUrl: './kit-select.css',
})
export class KitSelect implements FormValueControl<string> {
  private readonly injector = inject(Injector);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly fieldLabel = inject(KIT_FIELD_LABEL, { optional: true });

  /** Present when a `[formField]` binds this select; the bound `value` then wins over `selectedValue`. */
  private readonly formField = inject(FORM_FIELD, {
    optional: true,
    self: true,
  });

  /** The picked value, for a `[formField]` binding (or a `[(value)]` caller). A pick always sets it. */
  readonly value = model('');

  /** Emits on focus leaving the trigger and its popup together, so a bound field becomes touched. */
  readonly touch = output<void>();

  readonly options = input.required<readonly KitSelectOption[]>();
  readonly selectedValue = input<string | null>(null);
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

  /** Emits the picked option's `value`, on every pick. */
  readonly choose = output<string>();

  protected readonly open = signal(false);
  protected readonly listboxId = `fleet-kit-select-${nextId++}`;
  protected readonly triggerId = `${this.listboxId}-trigger`;

  private readonly trigger = viewChild<ElementRef<HTMLButtonElement>>('triggerEl');

  /** The value on show: the bound field's when a `[formField]` binds this select, else the caller's `selectedValue`. */
  protected readonly shown = computed<string | null>(() => (this.formField ? this.value() : this.selectedValue()));
  /** The matched option's label, else the raw value (a stale URL value matches no option), else empty. */
  protected readonly selectedLabel = computed(() => {
    const value = this.shown();
    return this.options().find((o) => o.value === value)?.label ?? value ?? '';
  });
  /** The chosen option's swatch colour and label, when it carries one. */
  protected readonly selectedSwatch = computed(() => {
    const option = this.options().find((o) => o.value === this.shown());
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
  /** The listbox selection: the shown value, only while it is among the options (the listbox rejects any other). */
  protected readonly selection = computed(() => {
    const value = this.shown();
    return value !== null && this.options().some((o) => o.value === value) ? [value] : [];
  });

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

  protected pick(value: string): void {
    if (this.disabled() || this.options().find((o) => o.value === value)?.disabled) return;
    this.value.set(value);
    this.choose.emit(value);
    this.close();
  }

  protected close(): void {
    if (!this.open()) return;
    this.setOpen(false);
    this.trigger()?.nativeElement.focus();
  }
}

let nextId = 0;
