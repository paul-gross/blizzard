import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { FLEET_MARKS, NO_FLEET_MARKS, namePart } from 'fleet/core';
import { FIXTURE_NOW, fixtureInstant } from 'fleet/testing';

import type { DeliveryRow } from './delivery.model';
import { DeliveryList } from './delivery-list';

const ROW: DeliveryRow = {
  chunk: { chunkId: 'ch_pr', shortId: 'C-0001', lines: [], titlesPending: false, tint: null, projectName: null },
  at: fixtureInstant(-60),
  stage: 0,
  bounce: null,
  line: null,
  step: [namePart('graph', 'gr_1', 'adv-dwf'), { text: '/' }, namePart('node', 'nd_1', 'deliver')],
  landing: null,
  ended: false,
  links: [],
  icon: { lane: 'running', status: 'running' },
  statusColor: '',
};

describe('DeliveryList', () => {
  it("draws a row's step by its marks, the hover text in words", async () => {
    TestBed.configureTestingModule({
      imports: [DeliveryList],
      providers: [
        provideZonelessChangeDetection(),
        { provide: FLEET_MARKS, useValue: signal({
          ...NO_FLEET_MARKS,
          graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]),
          node: new Map([['nd_1', { emoji: '🚢', iconUrl: null }]]),
        }) },
      ],
    });
    const fixture = TestBed.createComponent(DeliveryList);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', { delivering: [ROW], delivered: [] });
    fixture.componentRef.setInput('now', FIXTURE_NOW);
    await fixture.whenStable();
    const step = (fixture.nativeElement as HTMLElement).querySelector('.who .step');

    expect(step?.textContent).toBe('📦/🚢');
    expect(step?.getAttribute('title')).toBe('adv-dwf/deliver');
  });
});
