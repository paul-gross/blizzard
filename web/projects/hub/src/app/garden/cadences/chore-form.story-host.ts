import { Component, input, signal } from '@angular/core';
import { form, submit } from '@angular/forms/signals';

import type { Urgency } from 'fleet/core';
import type { KitAsyncStateValue } from 'fleet/kit';

import { type ChoreDraft, EMPTY_CHORE_DRAFT } from '../core/cadence.domain';
import { choreEditRules } from './chore.form';
import { FleetChoreForm } from './chore-form';

/**
 * The chore edit form over a `form()` this host owns, as its container owns one. `draft` seeds the fields; `touched`
 * touches every field so rule failures show; `formError` lands a hub refusal on the form line.
 */
@Component({
  selector: 'app-story-chore-form',
  imports: [FleetChoreForm],
  templateUrl: './chore-form.form-story.html',
})
export class ChoreFormStoryHost {
  readonly draft = input<Partial<ChoreDraft>>({});
  readonly touched = input(false);
  readonly formError = input<string | null>(null);
  readonly urgencies = input<readonly Urgency[]>([]);
  readonly heldMode = input<string | null>(null);
  readonly scopeOptions = input<readonly string[]>([]);
  readonly scopesState = input<KitAsyncStateValue>('ready');

  private readonly model = signal<ChoreDraft>(EMPTY_CHORE_DRAFT);
  protected readonly editForm = form(this.model, choreEditRules);

  constructor() {
    queueMicrotask(() => this.seed());
  }

  private seed(): void {
    this.model.set({ ...EMPTY_CHORE_DRAFT, ...this.draft() });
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
