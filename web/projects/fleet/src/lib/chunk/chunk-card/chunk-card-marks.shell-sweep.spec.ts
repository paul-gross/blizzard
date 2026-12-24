import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands } from 'vitest/browser';

import { FLEET_MARKS, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';
import { ChunkCard } from './chunk-card';
import type { ChunkCardView } from './chunk-card.model';

/**
 * A card whose step is drawn wholly in marks holds all of them on a narrow column, whatever else is on its step row.
 * See `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep.
 */
const VIEW: ChunkCardView = {
  chunkId: 'ch_01mark0000000000000000000',
  shortId: 'C-MARK',
  status: 'waiting',
  tone: 'waiting',
  statusWord: 'waiting on a human answer',
  step: [
    { text: 'adv-dwf', of: { owner: 'graph', id: 'gr_1' } },
    { text: '/' },
    { text: 'pre-release', of: { owner: 'node', id: 'nd_1' } },
    { text: ' · ' },
    { text: 'amd-9950x', of: { owner: 'runnerHost', id: 'rn_1' } },
    { text: '/' },
    { text: 'r-claude', of: { owner: 'runner', id: 'rn_1' } },
  ],
  stepTitle: null,
  workLines: [{ label: 'hub#7', title: 'Migrate the event log' }],
  itemsRead: true,
};

const MARKS = signal({
  ...NO_FLEET_MARKS,
  graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]),
  node: new Map([['nd_1', { emoji: '🔎', iconUrl: null }]]),
  runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
  runnerHost: new Map([['rn_1', { emoji: '🏠', iconUrl: null }]]),
});

describe('chunk card marks shell sweep (web:shell-sweep)', () => {
  beforeAll(async () => {
    const style = document.createElement('style');
    style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
    document.head.appendChild(style);
  });

  it('never cuts a step drawn in marks, on a narrow gated card with a long status', async () => {
    await TestBed.configureTestingModule({
      imports: [ChunkCard],
      providers: [provideZonelessChangeDetection(), { provide: FLEET_MARKS, useValue: MARKS }],
    }).compileComponents();
    const fixture = TestBed.createComponent(ChunkCard);
    fixture.componentRef.setInput('card', VIEW);
    fixture.componentRef.setInput('gated', true);
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    document.body.appendChild(root);
    try {
      for (let width = 180; width <= 320; width += 20) {
        root.style.width = `${width}px`;
        await fixture.whenStable();
        const step = root.querySelector<HTMLElement>('[data-testid="chunk-node"]')!;
        const card = root.querySelector('[data-testid="chunk-card"]')!.getBoundingClientRect();
        expect(step.scrollWidth, `${width}px: cut`).toBeLessThanOrEqual(step.clientWidth);
        expect(step.getBoundingClientRect().right, `${width}px: past the card`).toBeLessThanOrEqual(card.right);
      }
    } finally {
      root.remove();
    }
  });
});
