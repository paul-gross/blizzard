import { Component, inject, input, signal } from '@angular/core';
import { form, submit } from '@angular/forms/signals';
import { FLEET_CLOCK, zoneOptions } from 'fleet/core';

import { type CadenceDraft, EMPTY_CADENCE_DRAFT } from '../core/cadence.domain';
import { cadenceEditRules } from './cadence.form';
import { FleetCadenceForm } from './cadence-form';

/**
 * The cadence edit form over a `form()` this host owns, as its containers own one. `draft` seeds the fields; `touched`
 * touches every field so rule failures show; `formError` lands a hub refusal on the form line.
 */
@Component({
  selector: 'app-story-cadence-form',
  imports: [FleetCadenceForm],
  templateUrl: './cadence-form.form-story.html',
})
export class CadenceFormStoryHost {
  readonly draft = input<Partial<CadenceDraft>>({});
  readonly touched = input(false);
  readonly formError = input<string | null>(null);

  private readonly model = signal<CadenceDraft>(EMPTY_CADENCE_DRAFT);
  protected readonly editForm = form(this.model, cadenceEditRules);
  /** The zones the form offers, as its container computes them on opening. */
  protected readonly zones = zoneOptions(inject(FLEET_CLOCK)());

  constructor() {
    queueMicrotask(() => this.seed());
  }

  private seed(): void {
    this.model.set({ ...EMPTY_CADENCE_DRAFT, ...this.draft() });
    if (this.touched()) this.editForm().markAsTouched();
    const formError = this.formError();
    if (formError !== null) {
      void submit(this.editForm, async () => [{ kind: 'hub', fieldTree: this.editForm, message: formError }]);
    }
  }

  protected onSave(): void {
    void submit(this.editForm, async () => undefined);
  }
}
