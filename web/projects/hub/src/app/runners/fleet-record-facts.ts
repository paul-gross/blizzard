import { ChangeDetectionStrategy, Component, type TemplateRef, computed, input, viewChild } from '@angular/core';

import { type KitFact, KitFactList } from 'fleet/kit';
import type { FleetRecordFact } from './fleet-page.model';

/** Registration and addition dates, preceded by the last report on a host. */
@Component({
  selector: 'app-fleet-record-facts',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitFactList],
  templateUrl: './fleet-record-facts.html',
  styles: `:host { display: block; } .date { color: var(--c-meta); }`,
})
export class FleetRecordFacts {
  readonly facts = input.required<readonly FleetRecordFact[]>();
  readonly lastReport = input<TemplateRef<unknown>>();

  private readonly registered = viewChild.required<TemplateRef<unknown>>('registered');
  private readonly added = viewChild.required<TemplateRef<unknown>>('added');
  protected readonly rows = computed<readonly KitFact[]>(() => {
    const rows: KitFact[] = this.facts().map((fact) => {
      if (fact.dateRole === 'registered') return { label: fact.label, testid: fact.testid, template: this.registered() };
      if (fact.dateRole === 'added') return { label: fact.label, testid: fact.testid, template: this.added() };
      return fact;
    });
    const report = this.lastReport();
    if (report) rows.unshift({ label: 'Last report', template: report, testid: 'fleet-fact-last-report' });
    return rows;
  });

  protected factValue(role: 'registered' | 'added'): string | undefined {
    return this.facts().find((fact) => fact.dateRole === role)?.value;
  }
}
