import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { type FieldTree, FormField } from '@angular/forms/signals';

import { type Urgency } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitCheckbox, KitField, KitForm, KitOption, KitOptionGroup, KitTextInput } from 'fleet/kit';
import { KitSelect } from 'fleet/kit/select';

import type { ChoreDraft } from '../core/cadence.domain';
import { urgencyOptions } from '../../core/urgency-options.model';
import { choreModeLabel } from './cadence-vocabulary';

/**
 * One chore as its edit form. Presentational: it renders the field tree and scope options it is handed, and its
 * container owns the draft, the rules, the routine's linked scopes and their read state, and the save. A mode this build does not know is offered as
 * itself ({@link heldMode}), so saving an untouched chore never rewrites it.
 */
@Component({
  selector: 'app-chore-form',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormField, KitAsyncState, KitCheckbox, KitField, KitForm, KitOption, KitOptionGroup, KitSelect, KitTextInput],
  templateUrl: './chore-form.html',
  styleUrl: './chore-form.css',
})
export class FleetChoreForm {
  readonly form = input.required<FieldTree<ChoreDraft>>();
  readonly urgencies = input<readonly Urgency[]>([]);
  /** The mode the chore held when the form opened — kept on offer after another is picked. */
  readonly heldMode = input<string | null>(null);
  /** The scopes offered when the chore runs over chosen ones: its routine's linked scopes, then any chosen unlinked. */
  readonly scopeOptions = input<readonly string[]>([]);
  /** Where the scope options stand while the routine's linked scopes are read. */
  readonly scopesState = input.required<KitAsyncStateValue>();
  readonly testid = input('gardening-chore-form');

  readonly save = output<void>();
  // Named `cancel` as the forms spec declares, matching the kit form it forwards.
  // eslint-disable-next-line @angular-eslint/no-output-native
  readonly cancel = output<void>();

  /** The known modes, and the held one when this build does not know it. */
  protected readonly modes = computed<readonly { value: string; label: string }[]>(() => {
    const known = choreModeLabel.keys.map((mode) => ({ value: mode, label: choreModeLabel(mode) }));
    const held = this.heldMode();
    return held === null || choreModeLabel.has(held) ? known : [...known, { value: held, label: held }];
  });

  protected isChosen(slug: string): boolean {
    return this.form().scopes().value().includes(slug);
  }

  protected toggleScope(slug: string, checked: boolean): void {
    const field = this.form().scopes();
    const rest = field.value().filter((s) => s !== slug);
    field.value.set(checked ? [...rest, slug] : rest);
    field.markAsTouched();
  }

  protected readonly urgencyOptions = computed(() =>
    urgencyOptions(this.urgencies(), {
      key: 'slug',
      retired: { current: this.form().urgency().value() || null },
      inherit: { label: 'Routine default', name: null },
    }),
  );
}
