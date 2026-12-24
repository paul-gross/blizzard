import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { FLEET_MARKS, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';
import { awaitingDecision, awaitingHuman } from 'fleet/testing';
import type { AwaitingDecision } from './awaiting-human.domain';
import { ChunkAwaitingHuman } from './chunk-awaiting-human';

describe('ChunkAwaitingHuman marks', () => {
  async function render(decision: Partial<AwaitingDecision>): Promise<HTMLElement> {
    TestBed.configureTestingModule({
      imports: [ChunkAwaitingHuman],
      providers: [
        provideZonelessChangeDetection(),
        { provide: FLEET_MARKS, useValue: signal({
          ...NO_FLEET_MARKS,
          node: new Map([['nd_gate', { emoji: '🚦', iconUrl: null }]]),
          runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
        }) },
      ],
    });
    const fixture = TestBed.createComponent(ChunkAwaitingHuman);
    fixture.componentRef.setInput('section', 'decisions');
    fixture.componentRef.setInput('state', awaitingHuman({
      chunk_id: 'ch_01gate',
      decision: awaitingDecision({ node_id: 'nd_gate', node_name: 'approve-gate', ...decision }),
    }));
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  it("draws an open gate's node and the runner imposing it with their marks beside their names", async () => {
    const el = await render({ imposed_by_runner_id: 'rn_1', imposed_by_runner_name: 'r-claude' });
    expect(el.querySelector('[data-testid="open-decision"] [data-testid="decision-node"]')?.textContent).toBe('🚦approve-gate');
    expect(el.querySelector('[data-testid="decision-origin-runner"]')?.textContent).toMatch(/🤖.*r-claude$/u);
  });

  it("draws a resolved gate's node with its mark beside its name", async () => {
    const el = await render({ resolved_choice: 'approve', resolved_by: 'alice', resolved_at: '2026-07-13T00:02:00Z' });
    expect(el.querySelector('[data-testid="resolved-decision"] [data-testid="decision-node"]')?.textContent).toBe('🚦approve-gate');
  });
});
