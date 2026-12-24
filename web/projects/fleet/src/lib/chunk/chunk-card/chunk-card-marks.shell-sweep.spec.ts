import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands } from 'vitest/browser';

import { FLEET_MARKS, type FleetMarks, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';
import { ChunkCard } from './chunk-card';
import type { ChunkCardView } from './chunk-card.model';

/**
 * A card whose step is drawn wholly in marks shows all of them on a column of any width, whatever else is on its step row,
 * and clips like text while an image among them is not drawn.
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

const MARKS = signal<FleetMarks>({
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

  async function mount(marks: typeof MARKS) {
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({
      imports: [ChunkCard],
      providers: [provideZonelessChangeDetection(), { provide: FLEET_MARKS, useValue: marks }],
    }).compileComponents();
    const fixture = TestBed.createComponent(ChunkCard);
    fixture.componentRef.setInput('card', VIEW);
    fixture.componentRef.setInput('gated', true);
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    document.body.appendChild(root);
    const resize = async (width: number) => {
      root.style.width = `${width}px`;
      await fixture.whenStable();
    };
    return { root, resize, step: root.querySelector<HTMLElement>('[data-testid="chunk-node"]')! };
  }

  it('shows every mark of a step, down to a column narrower than the marks', async () => {
    const { root, resize, step } = await mount(MARKS);
    try {
      for (let width = 80; width <= 320; width += 4) {
        await resize(width);
        const box = step.getBoundingClientRect();
        expect(step.scrollWidth, `${width}px: cut`).toBeLessThanOrEqual(step.clientWidth);
        expect(box.right, `${width}px: past the card`).toBeLessThanOrEqual(root.getBoundingClientRect().right);
        const marks = [...step.querySelectorAll('span.mark > fleet-kit-mark')].map((mark) => mark.getBoundingClientRect());
        expect(marks).toHaveLength(4);
        for (const mark of marks) expect(mark.right, `${width}px: a mark is cut`).toBeLessThanOrEqual(box.right + 0.5);
      }
    } finally {
      root.remove();
    }
  });

  it('keeps to one line while an image is not drawn, the name standing in for it', async () => {
    const failed = signal({ ...MARKS(), node: new Map([['nd_1', { emoji: null, iconUrl: 'data:image/png;base64,AA==' }]]) });
    const { root, resize, step } = await mount(failed);
    try {
      await resize(180);
      expect(step.textContent).toContain('pre-release');
      expect(step.getClientRects()).toHaveLength(1);
      expect(step.getBoundingClientRect().height).toBeLessThan(24);
      expect(getComputedStyle(step).whiteSpace).toBe('nowrap');
    } finally {
      root.remove();
    }
  });
});
