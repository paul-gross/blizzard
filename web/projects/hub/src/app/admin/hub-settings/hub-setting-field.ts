import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { KitErrorLine, KitNumberInput, KitTextInput } from 'fleet/kit';
import { KitSelect } from 'fleet/kit/select';

import { statusOf, textOf, type SettingDraft, type SettingFieldVm } from './hub-settings-draft.model';
import { HubSettingSwitch } from './hub-setting-switch';

/** One setting, settings-page style: title, raw key, prose, its control, its default, and its error. */
@Component({
  selector: 'app-hub-setting-field',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitErrorLine, KitNumberInput, KitSelect, KitTextInput, HubSettingSwitch],
  templateUrl: './hub-setting-field.html',
  styleUrl: './hub-setting-field.css',
})
export class HubSettingField {
  readonly field = input.required<SettingFieldVm>();
  readonly disabled = input(false);
  /** The hub's refusal for this key from the last save. */
  readonly serverError = input<string | null>(null);
  readonly draftChange = output<SettingDraft>();

  protected readonly status = computed(() => statusOf(this.field()));
  protected readonly key = computed(() => this.field().spec.key);
  protected readonly kind = computed(() => this.field().spec.kind);
  protected readonly inputId = computed(() => `hub-setting-${this.key()}-input`);
  protected readonly unitOptions = computed(() => {
    const kind = this.kind();
    return kind.type === 'number' && kind.units ? kind.units.map((u) => ({ value: String(u.factor), label: u.label, testid: `${this.inputId()}-unit-${u.factor}` })) : [];
  });
  protected readonly baseUnit = computed(() => {
    const kind = this.kind();
    return kind.type === 'number' && !kind.units ? kind.base : null;
  });
  protected readonly members = computed(() => this.field().draft.text.split(',').filter(Boolean));
  protected readonly error = computed(() => {
    const f = this.field();
    if (f.draft.reset) return this.serverError();
    return ('error' in f.parsed ? f.parsed.error : null) ?? this.serverError();
  });

  protected setText(text: string): void {
    const { unit } = this.field().draft;
    this.draftChange.emit({ text, unit, reset: false });
  }

  protected setBool(on: boolean): void {
    this.setText(on ? 'true' : 'false');
  }

  protected toggleMember(value: string, on: boolean): void {
    const kind = this.kind();
    if (kind.type !== 'set') return;
    const now = new Set(this.members());
    if (on) now.add(value);
    else now.delete(value);
    this.setText(kind.choices.map((c) => c.value).filter((v) => now.has(v)).join(','));
  }

  /** Shows the current value in the new unit, carrying the exact value so the switch never changes it. */
  protected setUnit(factor: string): void {
    const f = this.field();
    const unit = Number(factor);
    const value = 'value' in f.parsed ? f.parsed.value : null;
    if (typeof value !== 'number') {
      this.draftChange.emit({ ...f.draft, unit });
      return;
    }
    this.draftChange.emit({ text: textOf(f.spec, value, unit), unit, reset: f.draft.reset, exact: value });
  }

  /** Shows the default and marks the key to be unset on save. */
  protected resetToDefault(): void {
    const f = this.field();
    const unit = f.draft.unit;
    this.draftChange.emit({ text: textOf(f.spec, f.row.default, unit), unit, reset: true });
  }
}
