import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';

import { KitField, KitForm, KitTextInput } from 'fleet/kit';
import { type KitChipOption } from 'fleet/kit/chips';
import { type ComboOption, KitCombobox } from 'fleet/kit/combobox';
import { KitSelect } from 'fleet/kit/select';

import { CADENCE_ANCHORS, type CadenceDraft } from '../core/cadence.domain';

const ANCHOR_OPTIONS: readonly KitChipOption[] = [
  { value: 'unstated', label: 'unstated' },
  ...CADENCE_ANCHORS.map((anchor) => ({ value: anchor, label: anchor })),
];

/**
 * A cadence's name and rhythm as its edit form; the slug is fixed. Presentational: it renders the field tree it is
 * handed, and its container owns the draft, the rules, and the save.
 */
@Component({
  selector: 'app-cadence-form',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormField, KitCombobox, KitField, KitForm, KitSelect, KitTextInput],
  templateUrl: './cadence-form.html',
  styleUrl: './cadence-form.css',
})
export class FleetCadenceForm {
  readonly form = input.required<FieldTree<CadenceDraft>>();
  /** The zones the Zone field offers, each with its offset; the container computes them as the form opens. */
  readonly zones = input<readonly ComboOption[]>([]);
  /** The prefix every field's test id carries. */
  readonly testid = input('gardening-cadence-form');

  readonly save = output<void>();
  // Named `cancel` as the forms spec declares, matching the kit form it forwards.
  // eslint-disable-next-line @angular-eslint/no-output-native
  readonly cancel = output<void>();

  protected readonly anchorOptions = ANCHOR_OPTIONS;
}
