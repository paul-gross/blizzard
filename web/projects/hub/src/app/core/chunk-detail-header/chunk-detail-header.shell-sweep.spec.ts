import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { page } from 'vitest/browser';
import { vi } from 'vitest';

import { type ChunkDetailAggregate as ChunkDetail } from 'fleet/chunk-page';
import { runnerDisplayName } from 'fleet/core';
import { chunkControlStub, domainChunkDetail as chunkDetail } from 'fleet/testing';
import { ChunkDetailHeader } from './chunk-detail-header';

/**
 * The dock header at narrow widths, under a real browser — see `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep.
 *
 * Mounts the header with every in-flow control live at once (a routed, pausable chunk with
 * a long runner identity) and sweeps that nothing overflows the dock's right edge, at 800px
 * and at 390/320px (`bzh:narrow-viewport-tier-rule`); a second case does the same for the
 * open `⋯` menu's items, Pause among them; a third keeps the claim line's compact runner id
 * inside the chip's visible box however much of the name it clips.
 *
 * The selector list below is asserted against an exact count, not merely non-empty: a
 * hard-coded list that silently misses a newly added control is a sweep that stays green
 * over the very control it exists to measure.
 */
const DETAIL: ChunkDetail = chunkDetail({
  graph_name: null,
  current_node_name: null,
  chunk_id: 'ch_01dockwidth0000000000000000',
  graph_id: 'gr_1',
  status: 'ready',
  urgency: { id: 'normal', slug: 'normal' },
  pausable: true,
  completable: true,
  deletable: true,
  current_node_id: 'nd_build',
  latest_epoch: 1,
  work_refs: [],
  history: [],
  artifacts: [],
  route: {
    runner_id: 'rn_01M49GZR9G2S7PT1TB5ZT4E4AX',
    runner_name: 'a-long-runner-name-that-wraps-under-a-narrow-column',
    workspace_id: 'ws_01',
    environment_ids: ['env_01'],
  },
});

/** The same chunk claimed by a runner with a typical name — 12 characters, inside the 13 the claim line holds whole. */
const TYPICAL_NAME_DETAIL: ChunkDetail = {
  ...DETAIL,
  route: { ...DETAIL.route!, runner_name: 'runner-local' },
};

const WIDTHS = [800, 390, 320];

/** Every in-flow control the fixture above makes live at once — Pause, Detach,
 * Complete, and Delete live in the `⋯` trigger's own menu. */
const SWEPT = ['chunk-actions-menu', 'detail-close'] as const;

/** The menu panel's own items, once opened — a routed, pausable, deletable chunk
 * (`blocking` gate open) makes all four live at once. */
const MENU_ITEMS = [
  'pause-chunk',
  'detach-chunk',
  'complete-chunk',
  'delete-chunk',
] as const;

async function renderHeader(
  width: number,
  detail: ChunkDetail = DETAIL,
  runnerHosts: ReadonlyMap<string, string> = new Map(),
): Promise<{
  root: HTMLElement;
  fixture: ReturnType<typeof TestBed.createComponent<ChunkDetailHeader>>;
}> {
  TestBed.resetTestingModule();
  await TestBed.configureTestingModule({
    imports: [ChunkDetailHeader],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(ChunkDetailHeader);
  fixture.componentRef.setInput('detail', detail);
  fixture.componentRef.setInput('renderedStatus', detail.status as string);
  fixture.componentRef.setInput('control', {
    ...chunkControlStub(),
    urgency: { values: signal([
      { id: 'normal', slug: 'normal', name: 'Normal', default: true, retired: false, place: 1, color: 'blue', emoji: null, icon: null },
      { id: 'urgent', slug: 'urgent', name: 'Urgent', default: false, retired: false, place: 2, color: 'red', emoji: '🔥', icon: null },
    ]), pending: () => null, set: vi.fn() },
  });
  fixture.componentRef.setInput('runnerHosts', runnerHosts);
  await fixture.whenStable();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await page.viewport(width, 400);
  return { root, fixture };
}

/** The range over the first `length` characters an element draws, whichever elements hold them. */
function leadRange(host: HTMLElement, length: number): Range {
  const range = document.createRange();
  range.setStart(host, 0);
  const texts = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
  let left = length;
  while (texts.nextNode()) {
    const text = texts.currentNode as Text;
    if (text.data.trim() === '') continue;
    if (text.data.length >= left) {
      range.setEnd(text, left);
      return range;
    }
    left -= text.data.length;
  }
  throw new Error(`the element draws fewer than ${length} characters`);
}

describe('chunk detail header action row shell sweep (web:shell-sweep)', () => {
  for (const width of WIDTHS) {
    it(`keeps every dock control within the header's own edge at width ${width}`, async () => {
      const { root } = await renderHeader(width);
      try {
        // The host is `display: contents` (no box of its own) — `.d-head` is the
        // actual header element every control's edge is measured against.
        const headerRect = root
          .querySelector('.d-head')!
          .getBoundingClientRect();
        const controls = root.querySelectorAll<HTMLElement>(
          SWEPT.map((t) => `[data-testid="${t}"]`).join(', '),
        );
        expect(
          controls.length,
          `width ${width}: fixture defect — expected every control in SWEPT to render, got ` +
            Array.from(controls)
              .map((c) => c.dataset['testid'])
              .join(', '),
        ).toBe(SWEPT.length);
        for (const control of Array.from(controls)) {
          const rect = control.getBoundingClientRect();
          expect(
            rect.right,
            `width ${width}: ${control.dataset['testid']}'s right edge (${rect.right}) overflows the header's own (${headerRect.right})`,
          ).toBeLessThanOrEqual(headerRect.right + 0.5);
        }
      } finally {
        root.remove();
      }
    });

    it(`keeps the opened ⋯ menu's own items on-viewport at width ${width}`, async () => {
      const { root, fixture } = await renderHeader(width);
      try {
        root
          .querySelector<HTMLElement>('[data-testid="chunk-actions-menu"]')
          ?.click();
        await fixture.whenStable();

        // The CDK renders the panel into an overlay attached to `document.body`,
        // not inside the fixture's own element (`kit-menu.spec.ts`'s own convention).
        const items = document.body.querySelectorAll<HTMLElement>(
          MENU_ITEMS.map((t) => `[data-testid="${t}"]`).join(', '),
        );
        expect(
          items.length,
          `width ${width}: fixture defect — expected every item in MENU_ITEMS to render, got ` +
            Array.from(items)
              .map((c) => c.dataset['testid'])
              .join(', '),
        ).toBe(MENU_ITEMS.length);
        for (const item of Array.from(items)) {
          const rect = item.getBoundingClientRect();
          expect(
            rect.right,
            `width ${width}: menu item ${item.dataset['testid']}'s right edge (${rect.right}) overflows the viewport (${width})`,
          ).toBeLessThanOrEqual(width + 0.5);
          expect(
            rect.left,
            `width ${width}: menu item ${item.dataset['testid']} renders off-screen to the left`,
          ).toBeGreaterThanOrEqual(-0.5);
        }
      } finally {
        root.remove();
      }
    });

    it(`renders urgency read-only at width ${width}`, async () => {
      const { root, fixture } = await renderHeader(width);
      try {
        expect(root.querySelector('[data-testid="chunk-urgency"]')?.textContent).toBe('Normal');
        expect(root.querySelector('[data-testid="chunk-urgency-menu"]')).toBeNull();
      } finally { fixture.destroy(); root.remove(); }
    });

    it(`keeps the claim line's compact runner id readable at width ${width}`, async () => {
      const { root } = await renderHeader(width);
      try {
        const chip = root.querySelector<HTMLElement>(
          '[data-testid="route-info"]',
        )!;
        // Through the separator: an ellipsis that clips the name lands on it at the earliest.
        const named = runnerDisplayName(DETAIL.route!.runner_id, 'n');
        const lead = named.slice(0, -1);
        const drawn = chip.textContent.trimStart();
        expect(
          drawn.startsWith(lead),
          `width ${width}: the chip reads ${JSON.stringify(drawn)}`,
        ).toBe(true);
        const range = leadRange(chip, lead.length);
        const visibleRight =
          chip.getBoundingClientRect().left + chip.clientWidth;
        expect(
          range.getBoundingClientRect().right,
          `width ${width}: the chip clips its lead ${JSON.stringify(lead)} (visible to ${visibleRight})`,
        ).toBeLessThanOrEqual(visibleRight + 0.5);
      } finally {
        root.remove();
      }
    });
  }

  // Desktop and a typical phone: at 320px this header's long fixture squeezes the close button.
  for (const width of [800, 390]) {
    it(`draws the ⋮ trigger and the close button as equal rounded squares at width ${width}`, async () => {
      const { root } = await renderHeader(width);
      try {
        for (const testid of SWEPT) {
          const control = root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!;
          const rect = control.getBoundingClientRect();
          expect([rect.width, rect.height], `width ${width}: ${testid}`).toEqual([30, 30]);
          expect(getComputedStyle(control).borderRadius, `width ${width}: ${testid}`).toBe('3px');
        }
      } finally {
        root.remove();
      }
    });
  }

  it('shows a typical display name whole on the claim line at width 800', async () => {
    const { root } = await renderHeader(800, TYPICAL_NAME_DETAIL);
    try {
      const chip = root.querySelector<HTMLElement>(
        '[data-testid="route-info"]',
      )!;
      expect(chip.textContent).toBe('R-E4AX.runner-local');
      expect(
        chip.scrollWidth,
        `the chip clips ${JSON.stringify(chip.textContent)}`,
      ).toBeLessThanOrEqual(chip.clientWidth);
    } finally {
      root.remove();
    }
  });

  it('names a typical runner by its host whole on the claim line at width 800', async () => {
    const { root } = await renderHeader(
      800,
      TYPICAL_NAME_DETAIL,
      new Map([[DETAIL.route!.runner_id, 'atlas']]),
    );
    try {
      const chip = root.querySelector<HTMLElement>(
        '[data-testid="route-info"]',
      )!;
      expect(chip.textContent).toBe('atlas/runner-local');
      expect(
        chip.scrollWidth,
        `the chip clips ${JSON.stringify(chip.textContent)}`,
      ).toBeLessThanOrEqual(chip.clientWidth);
    } finally {
      root.remove();
    }
  });
});
