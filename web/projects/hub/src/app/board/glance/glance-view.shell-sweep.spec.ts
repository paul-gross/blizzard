import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { TenantContext } from '../../core/auth/tenant-context';
import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { page } from 'vitest/browser';

import type { GlanceRow } from './glance-board.model';
import { GlanceView, type Vitals } from './glance-view';

const VITALS: Vitals = {
  needsYou: 2,
  running: 1,
  ready: 1,
  done: 1,
  runnersUpLabel: '7/257',
};

const LONG_TITLE = 'Add idempotency keys to POST /payments so retried requests from flaky mobile networks never double-charge a customer';

const row = (chunkId: string, fields: Partial<GlanceRow>): GlanceRow => ({
  chunkId,
  shortId: chunkId,
  lane: 'running',
  status: 'running',
  laneStatus: 'running',
  statusWord: null,
  node: 'build',
  nodeId: '',
  terminal: false,
  graphId: 'gr_1',
  graphName: null,
  graphProgress: [],
  completedAt: null,
  runner: null,
  gated: false,
  ask: null,
  lines: [],
  itemsRead: true,
  costUsd: 0,
  costPartial: false,
  estimatedCostUsd: null,
  projectColor: null,
  ...fields,
});

/**
 * The glance board's phone-width column, exercised in a real Chromium rather
 * than jsdom, which does not resolve its actual row positions or overflow. The
 * sequence is load-bearing: the vitals and the day's spend, then one list of
 * cards — attention and work in flight, READY over the divider over BACKLOG,
 * then completed work.
 *
 * See `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md`
 * §web:shell-sweep.
 */
describe('glance board layout shell sweep (web:shell-sweep)', () => {
  it('keeps its mobile sections ordered and overflow-free at phone widths', async () => {
    const pageErrors: string[] = [];
    const onError = (event: ErrorEvent) => pageErrors.push(event.message);
    const onRejection = (event: PromiseRejectionEvent) => pageErrors.push(String(event.reason));
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);

    await TestBed.configureTestingModule({
      imports: [GlanceView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(GlanceView);
    fixture.componentRef.setInput('vitals', VITALS);
    fixture.componentRef.setInput('list', {
      live: [
        row('ch_needs', { lane: 'needs', status: 'needs_human', laneStatus: 'needs_human', lines: [{ label: 'toy-api#4', title: LONG_TITLE }], ask: 'Review the delivery.' }),
        row('ch_gate', { lane: 'waiting', status: 'waiting_on_human', laneStatus: 'waiting_on_human', node: 'approve-a-very-long-gate-node-name-that-must-clip-inside-the-card', gated: true }),
        row('ch_motion', {
          node: 'deliver-a-very-long-node-name-that-must-clip-inside-the-card',
          lines: [{ label: 'toy-api#4', title: LONG_TITLE }],
          runner: { id: 'rn_1', host: 'a-very-long-runner-host-name', name: 'a-very-long-runner-name' },
          costUsd: 1.25,
        }),
      ],
      ready: [
        row('ch_next', { lane: 'ready', status: 'ready', laneStatus: 'ready', lines: [{ label: 'toy-web#5', title: null }], itemsRead: false }),
        row('ch_blocked', {
          lane: 'ready',
          status: 'ready',
          laneStatus: 'ready',
          blocked: { label: 'a-very-long-blocker-reference', counted: false, title: 'ch_prereq', state: 'waiting_on_human' },
        }),
      ],
      backlog: [row('ch_later', { lane: 'notready', status: 'not_ready' })],
      done: [row('ch_done', { lane: 'done', status: 'stopped', laneStatus: 'stopped', statusWord: 'stopped', lines: [{ label: 'blizzard#79', title: 'Done item' }] })],
    });
    fixture.componentRef.setInput('listState', 'ready');
    fixture.componentRef.setInput('spendState', 'ready');
    const root = fixture.nativeElement as HTMLElement;
    // The production route gives the host a bounded, scrolling height. This
    // sweep measures section flow, so let the standalone host grow instead of
    // flex-shrinking its panels into overlapping zero-height bodies.
    root.style.cssText = 'height: auto; overflow: visible;';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      for (const width of [390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const items = [...root.querySelectorAll<HTMLElement>('[data-testid="glance-list"] > li')];
        expect(items.map((li) => li.dataset['chunk'] ?? li.dataset['testid'])).toEqual([
          'ch_needs',
          'ch_gate',
          'ch_motion',
          'ch_next',
          'ch_blocked',
          'glance-ready-divider',
          'ch_later',
          'glance-done-divider',
          'ch_done',
        ]);
        for (let index = 1; index < items.length; index += 1) {
          expect(items[index].getBoundingClientRect().top, `${width}px: list item ${index} is not below the one before it`).toBeGreaterThan(
            items[index - 1].getBoundingClientRect().top,
          );
        }
        // The day's spend sits under the vitals strip and above the list.
        const spend = root.querySelector<HTMLElement>('[data-testid="glance-spend-panel"]')!;
        const vitals = root.querySelector<HTMLElement>('[data-testid="glance-vitals"]')!;
        expect(spend.getBoundingClientRect().top, `${width}px: spend is not below the vitals`).toBeGreaterThan(vitals.getBoundingClientRect().top);
        expect(items[0].getBoundingClientRect().top, `${width}px: the list is not below spend`).toBeGreaterThan(spend.getBoundingClientRect().top);
        // A card's head: the work ref holds the left, the short id the right, on one line.
        const motionRow = root.querySelector<HTMLElement>('[data-testid="glance-card"][data-chunk="ch_motion"]')!;
        const card = motionRow.getBoundingClientRect();
        const ref = motionRow.querySelector<HTMLElement>('.head [data-testid="glance-work-ref"]')!.getBoundingClientRect();
        const cid = motionRow.querySelector<HTMLElement>('.head .chunk-id')!.getBoundingClientRect();
        expect(Math.abs(ref.top - cid.top), `${width}px: the work ref and short id are not on one line`).toBeLessThan(4);
        expect(cid.left, `${width}px: the short id does not sit right of the work ref`).toBeGreaterThan(ref.right);
        expect(cid.right, `${width}px: the short id overflows its card`).toBeLessThanOrEqual(card.right);
        // The meta line holds one line: a long node and runner clip, and the cost keeps its place inside the card.
        const step = motionRow.querySelector<HTMLElement>('.step')!.getBoundingClientRect();
        const runner = motionRow.querySelector<HTMLElement>('[data-testid="glance-runner"]')!.getBoundingClientRect();
        const cost = motionRow.querySelector<HTMLElement>('[data-testid="glance-cost"]')!.getBoundingClientRect();
        expect(Math.abs(step.top - runner.top), `${width}px: the node and runner are not on one line`).toBeLessThan(4);
        expect(cost.right, `${width}px: the cost overflows its card`).toBeLessThanOrEqual(card.right);
        expect(runner.right, `${width}px: the runner runs into the cost`).toBeLessThanOrEqual(cost.left);
        const gateCard = root.querySelector<HTMLElement>('[data-testid="glance-card"][data-chunk="ch_gate"]')!;
        expect(gateCard.querySelector('.gate')!.getBoundingClientRect().right, `${width}px: the gate pill overflows its card`).toBeLessThanOrEqual(
          gateCard.getBoundingClientRect().right,
        );
        // A blocked marker keeps to the meta line, inside its card.
        const blockedRow = root.querySelector<HTMLElement>('[data-testid="glance-card"][data-chunk="ch_blocked"]')!;
        const marker = blockedRow.querySelector<HTMLElement>('fleet-chunk-blocked')!.getBoundingClientRect();
        const blockedStep = blockedRow.querySelector<HTMLElement>('.step')!.getBoundingClientRect();
        expect(Math.abs(marker.top - blockedStep.top), `${width}px: the blocked marker is not on the meta line`).toBeLessThan(4);
        expect(marker.right, `${width}px: the blocked marker overflows its card`).toBeLessThanOrEqual(blockedRow.getBoundingClientRect().right);
        // A long title wraps to two lines and clamps there.
        const title = motionRow.querySelector<HTMLElement>('[data-testid="glance-title"]')!;
        const lineHeight = parseFloat(getComputedStyle(title).lineHeight);
        expect(title.getBoundingClientRect().height, `${width}px: the title is not clamped to two lines`).toBeLessThanOrEqual(lineHeight * 2 + 1);
        const glance = root.querySelector<HTMLElement>('[data-testid="glance-board"]')!;
        expect(
          glance.scrollWidth,
          `${width}px: glance board overflows horizontally (${glance.scrollWidth} > ${glance.clientWidth})`,
        ).toBeLessThanOrEqual(glance.clientWidth);
      }
    } finally {
      root.remove();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });

  it('keeps a failed work line inside its card at phone widths', async () => {
    await TestBed.configureTestingModule({
      imports: [GlanceView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(GlanceView);
    fixture.componentRef.setInput('vitals', VITALS);
    fixture.componentRef.setInput('list', {
      live: [row('ch_failed', { lines: [{ label: 'toy-api#4', title: null, failure: LONG_TITLE }] })],
      ready: [],
      backlog: [],
      done: [],
    });
    fixture.componentRef.setInput('listState', 'ready');
    fixture.componentRef.setInput('spendState', 'empty');
    const root = fixture.nativeElement as HTMLElement;
    root.style.cssText = 'height: auto; overflow: visible;';
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      for (const width of [390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const card = root.querySelector<HTMLElement>('[data-testid="glance-card"]')!.getBoundingClientRect();
        const title = root.querySelector<HTMLElement>('[data-testid="glance-title"]')!;
        expect(title.textContent?.trim()).toBe('Failed to reach the forge');
        const rect = title.getBoundingClientRect();
        expect(rect.height, `${width}px: the failed line did not render`).toBeGreaterThan(0);
        expect(rect.left, `${width}px: the failed line starts outside its card`).toBeGreaterThanOrEqual(card.left);
        expect(rect.right, `${width}px: the failed line overflows its card`).toBeLessThanOrEqual(card.right);
      }
    } finally {
      root.remove();
    }
  });

  it('keeps every vital caption inside the strip in a padded 320px workshop', async () => {
    await page.viewport(320, 800);
    await TestBed.configureTestingModule({
      imports: [GlanceView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(GlanceView);
    fixture.componentRef.setInput('vitals', VITALS);
    fixture.componentRef.setInput('list', { live: [], ready: [], backlog: [], done: [] });
    fixture.componentRef.setInput('listState', 'empty');
    fixture.componentRef.setInput('spendState', 'empty');
    const root = fixture.nativeElement as HTMLElement;
    root.style.cssText = 'width: calc(100% - 32px); margin: 16px; height: auto; overflow: visible;';
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      await document.fonts.ready;
      const strip = root.querySelector<HTMLElement>('[data-testid="glance-vitals"]')!;
      expect(strip.scrollWidth).toBeLessThanOrEqual(strip.clientWidth);
      const captions = [...strip.querySelectorAll<HTMLElement>('.cell-caption')];
      expect(captions).toHaveLength(5);
      expect(captions[4].textContent).toBe('runners up');
      for (const caption of captions) {
        const cell = caption.parentElement!.getBoundingClientRect();
        const text = document.createRange();
        text.selectNodeContents(caption);
        for (const rect of text.getClientRects()) {
          expect(rect.left, caption.textContent!).toBeGreaterThanOrEqual(cell.left - 0.5);
          expect(rect.right, caption.textContent!).toBeLessThanOrEqual(cell.right + 0.5);
        }
      }
    } finally {
      root.remove();
    }
  });

  it.each([390, 320])('matches loaded summary height while captions wrap at %ipx', async (width) => {
    await page.viewport(width, 800);
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({ imports: [GlanceView], providers: [provideZonelessChangeDetection(), provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(GlanceView);
    fixture.componentRef.setInput('vitals', VITALS);
    fixture.componentRef.setInput('list', { live: [], ready: [], backlog: [], done: [] });
    fixture.componentRef.setInput('listState', 'empty');
    fixture.componentRef.setInput('spendState', 'empty');
    const root = fixture.nativeElement as HTMLElement;
    root.style.cssText = 'width: calc(100% - 32px); margin: 16px; height: auto; overflow: visible;';
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      await document.fonts.ready;
      const loaded = root.querySelector<HTMLElement>('[data-testid="glance-vitals"]')!.getBoundingClientRect().height;
      fixture.componentRef.setInput('vitalsLoading', true);
      await fixture.whenStable();
      const skeleton = root.querySelector<HTMLElement>('[data-testid="glance-vitals-loading"]')!.getBoundingClientRect().height;
      expect(skeleton).toBeCloseTo(loaded, 0);
    } finally { fixture.destroy(); root.remove(); }
  });
});

it('aligns the urgency mark with the lane gutter at phone width', async () => {
  TestBed.resetTestingModule();
  await TestBed.configureTestingModule({
    imports: [GlanceView],
    providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(new QueryClient()), { provide: TenantContext, useValue: { current: signal(null) } }],
  }).compileComponents();
  const fixture = TestBed.createComponent(GlanceView);
  fixture.componentRef.setInput('vitals', VITALS);
  fixture.componentRef.setInput('listState', 'ready');
  fixture.componentRef.setInput('spendState', 'ready');
  fixture.componentRef.setInput('urgencies', [
    { id: 'u', name: 'Urgent', slug: 'urgent', default: false, retired: false, color: '#000000', emoji: '🔥', icon: null },
    { id: 'normal', name: 'Normal', slug: 'normal', default: true, retired: false, color: 'red', emoji: null, icon: null },
  ]);
  fixture.componentRef.setInput('list', {
    live: [row('ch_urgent', { urgency: { id: 'u', slug: 'urgent' } }), row('ch_normal', { urgency: { id: 'normal', slug: 'normal' } })],
    ready: [], backlog: [],
    done: [row('ch_terminal', { terminal: true, urgency: { id: 'u', slug: 'urgent' } })],
  });
  await fixture.whenStable();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await page.viewport(320, 700);
  try {
    const card = root.querySelector<HTMLElement>('[data-testid="glance-card"]')!;
    const lane = card.querySelector<HTMLElement>('fleet-lane-icon')!;
    const mark = card.querySelector<HTMLElement>('.banner .mark')!;
    const banner = card.querySelector<HTMLElement>('.banner')!;
    const label = card.querySelector<HTMLElement>('.banner-label')!;
    const content = card.querySelector<HTMLElement>('.grow')!;
    expect(mark).not.toBeNull();
    expect(mark.getBoundingClientRect().left).toBeCloseTo(lane.getBoundingClientRect().left, 0);
    expect(mark.getBoundingClientRect().width).toBe(16);
    expect(label.getBoundingClientRect().left).toBeCloseTo(content.getBoundingClientRect().left, 0);
    expect(getComputedStyle(banner).backgroundColor).toBe('rgba(0, 0, 0, 0)');
    expect(getComputedStyle(banner).color).not.toBe('rgb(0, 0, 0)');
    for (const side of ['Top', 'Bottom', 'Left', 'Right'] as const) expect(getComputedStyle(banner)[`border${side}Width`]).toBe('0px');
    expect(root.querySelector('[data-chunk="ch_normal"] .banner')).toBeNull();
    expect(root.querySelector('[data-chunk="ch_terminal"] .banner')).toBeNull();
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth);
  } finally { root.remove(); }
});
