import { Component, input, signal } from '@angular/core';
import { form, submit } from '@angular/forms/signals';

import type { Urgency } from 'fleet/core';

import { EMPTY_ROUTINE_EDIT_DRAFT, type RoutineEditDraft } from '../core/routine.domain';
import { type RoutinePanelVm, FleetRoutinePanel } from './routine-panel';
import { routineEditSchema } from './routine.form';

/**
 * The routine panel with its Edit dialog open, over an edit `form()` this host owns as the detail container does.
 * `draft` seeds the fields; `fieldError` lands a hub refusal on the open field and `formError` on the form line, as a
 * revision conflict does. `touched` exposes client-side validation on the open field.
 */
@Component({
  selector: 'app-story-routine-panel-editing',
  imports: [FleetRoutinePanel],
  templateUrl: './routine-panel.form-story.html',
})
export class RoutinePanelEditingStoryHost {
  readonly vm = input.required<RoutinePanelVm>();
  /** Which field `fieldError` lands on. */
  readonly field = input<'graph' | 'urgency'>('graph');
  readonly draft = input<Partial<RoutineEditDraft>>({});
  readonly fieldError = input<string | null>(null);
  readonly formError = input<string | null>(null);
  readonly touched = input(false);
  readonly urgencies = input<readonly Urgency[]>([]);

  private readonly model = signal<RoutineEditDraft>(EMPTY_ROUTINE_EDIT_DRAFT);
  protected readonly tree = form(this.model, routineEditSchema(() => true));

  constructor() {
    queueMicrotask(() => this.seed());
  }

  private seed(): void {
    this.model.set({ ...EMPTY_ROUTINE_EDIT_DRAFT, graph: this.vm().record.graphName, ...this.draft() });
    const target = this.field() === 'graph' ? this.tree.graph : this.tree.urgency;
    if (this.touched()) target().markAsTouched();
    const fieldError = this.fieldError();
    const formError = this.formError();
    if (fieldError === null && formError === null) return;
    void submit(this.tree, async () => [
      ...(fieldError === null ? [] : [{ kind: 'hub', fieldTree: target, message: fieldError }]),
      ...(formError === null ? [] : [{ kind: 'hub', fieldTree: this.tree, message: formError }]),
    ]);
  }
}
