import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideRouter } from '@angular/router';
import {
  capacitiesView,
  hostRunnerView,
  hubConnectivityView,
  runnerAskView,
  runnerDashboardView,
  runnerStatusView,
  settle,
  stubRunnerClient,
  workItemEntry,
} from 'fleet/testing';
import { commands, page, userEvent } from 'vitest/browser';

import { type MachineChunkRow, machineChunkRows } from '../core/chunk-rows.model';
import type { PanelLease } from '../core/panel-reads.model';
import { LocalPanelMobile } from './app-panel-mobile';

const LEASE = (overrides: Partial<PanelLease> = {}): PanelLease => ({
  host_settings_revision: null,
  runner_settings_revision: null,
  lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNZPRR',
  chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
  graph_id: 'gr_1',
  node_id: 'nd_build',
  node_name: 'build',
  epoch: 2,
  session_id: 'sess-77',
  pid: 4821,
  environment_id: 'beta',
  workdir: '/ws/beta',
  created_at: '2026-07-16T11:00:00.000Z',
  last_heartbeat_at: '2026-07-16T11:59:26.000Z',
  state: 'running',
  liveness: 'live',
  display_status: 'running',
  closure_healthy: false,
  closed_at: null,
  closure_reason: null,
  stale_after_seconds: 3600,
  resolved_model: null,
  resolved_effort: null,
  harness_version: null,
  git_commits: [],
  harness_id: null,
  project_id: null,
  // A long runner name, so the card's step row has to hold it inside a phone's width too.
  owner: { runnerId: 'rn_1', name: 'r-claude-with-a-long-host-name', label: 'r-claude-with-a-long-host-name' },
  projectSlug: 'blizzard',
  ...overrides,
});

/** A live chunk and one waiting on an ask, tinted by their project — the board's two common card shapes. */
const MACHINE_CHUNKS: MachineChunkRow[] = machineChunkRows(
  [LEASE(), LEASE({ lease_id: 'lease_ask', chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYNASK1', state: 'parked', display_status: 'waiting-ask' })],
  [{ slug: 'blizzard', name: 'Blizzard', entries: ['blizzard'], color: 'cyan' }],
);

/** Five work items — enough to prove the lines genuinely stack rather than reflow. */
const FIVE_WORK_ITEMS = {
  items: Array.from({ length: 5 }, (_, i) =>
    workItemEntry({
    source: 'blizzard',
    ref: String(160 + i),
    label: `blizzard#${160 + i}`,
    web_url: `https://github.com/paul-gross/blizzard/issues/${160 + i}`,
    fetched_at: '2026-07-16T11:00:00.000Z',
    title: `work item title number ${i + 1} — long enough to wrap across two clamped lines on a narrow phone`,
    }),
  ),
};

/**
 * One open ask, shaped the way agents actually write them: paragraph breaks, a numbered
 * list, and — the part narrow width is the only tier that can judge — a bare unbroken
 * repo path far wider than a 320px phone. The ask list preserves these newlines
 * (`app-asks.ts` `.q`), and preserving them is exactly what stops lines breaking on
 * spaces alone, so the long token has to be proven to break rather than push the panel
 * sideways.
 */
/** An asks section body, as the dashboard carries it. */
interface AskSection { items: ReturnType<typeof runnerAskView>[] }

const LONG_ASK: AskSection = {
  items: [
    runnerAskView({
      question_id: 'qn_long',
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNZPRR',
      session_id: 'sess-77',
      options: [],
      asked_at: '2026-07-16T11:30:00.000Z',
      question:
        'The reported bug does not reproduce under any condition I can test. Details:\n\n' +
        '1. Code trace: the mutation already invalidates both query keys.\n' +
        '2. Live browser test: the board updated within 500ms.\n\n' +
        'The failing path is web/projects/fleet/src/lib/chunk/awaiting-human/chunk-awaiting-human.spec.ts\n\n' +
        'How should I proceed?',
    }),
    runnerAskView({
      question_id: 'qn_second',
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYNASK1',
      lease_id: 'lease_ask',
      session_id: 'sess-78',
      options: [],
      asked_at: '2026-07-16T11:30:00.000Z',
      question: 'A second question for the runner.',
    }),
  ],
};

/** A full `DashboardView` body, `asks` set to `asks` and every other section a
 * plausible/empty default, so the shell's default fallback cannot
 * leave the dashboard readers pending/malformed. */
function dashboardBody(asks: AskSection) {
  return runnerDashboardView({
    runner: runnerStatusView({
      runner_id: 'runner-local',
      capacities: capacitiesView({ bindings: [{ project: 'p', project_id: 'p', workspace_id: 'ws', agents: 4, used: 0, free: 4 }] }),
      hub: hubConnectivityView({ endpoint: 'http://127.0.0.1:8421' }),
    }),
    asks,
  });
}

/** The host's one runner, whose dashboard the rail's panels read. */
const HOST_RUNNERS = {
  items: [
    hostRunnerView({
      runner_id: 'rn_1',
      name: 'r-claude-with-a-long-host-name',
      bindings: [{ project: 'p', workspace_id: 'ws', agents: 4 }],
      max_agents: 4,
    }),
  ],
};

async function render(asks: AskSection = { items: [] }) {
  const stub = stubRunnerClient({
    'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': (_request, { runner_id }) =>
      runner_id === 'rn_1' ? FIVE_WORK_ITEMS : { items: [] },
    'GET /api/host/runners': () => HOST_RUNNERS,
    'GET /api/host/environments': () => ({ workspaces: [] }),
    'GET /api/host/workspaces': () => ({ items: [] }),
    'GET /api/host/subscriptions': () => ({ items: [] }),
    'GET /runners/{runner_id}/api/dashboard': () => dashboardBody(asks),
  });
  await TestBed.configureTestingModule({
    imports: [LocalPanelMobile],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter([]),
    ],
  }).compileComponents();
  const fixture = TestBed.createComponent(LocalPanelMobile);
  const defaults = {
    chunksTriadState: 'ready',
    machineChunks: MACHINE_CHUNKS,
    openAskCount: asks.items.length,
  };
  for (const [key, value] of Object.entries(defaults)) fixture.componentRef.setInput(key, value);
  await settle(fixture);
  return { fixture, stub };
}

/** The design tokens are a global stylesheet the app build loads, never a standalone mount —
 * injected so the tone colours the chunk cards bind resolve. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/** The computed colour a design token resolves to, read off a probe element. */
function tokenColor(token: string): string {
  const probe = document.createElement('span');
  probe.style.color = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}

// 390 (a typical phone) and 320 (the narrowest common phone) — the widths this
// shell is actually reached at, beneath the persistent mobile bottom tab bar.
const WIDTHS = [390, 320];

describe('runner mobile board shell sweep (web:shell-sweep)', () => {
  for (const width of WIDTHS) {
    it(`stacks a five-work-item chunk card's lines with no horizontal overflow at width ${width}`, async () => {
      const pageErrors: string[] = [];
      const onError = (e: ErrorEvent) => pageErrors.push(e.message);
      const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
      window.addEventListener('error', onError);
      window.addEventListener('unhandledrejection', onRejection);

      const { fixture, stub } = await render();
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const card = root.querySelector<HTMLElement>('[data-testid="chunk-card"]');
        expect(card, `width ${width}: no chunk card in the DOM`).not.toBeNull();

        // Past three items the card folds to its first two; opened, every item shows.
        card!.querySelector<HTMLElement>('[data-testid="chunk-title-fold"]')?.click();
        await fixture.whenStable();
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const lines = card!.querySelectorAll<HTMLElement>('.items .item');
        expect(lines.length, `width ${width}: expected 5 work-item lines`).toBe(5);

        const tops = Array.from(lines).map((line) => line.getBoundingClientRect().top);
        expect(new Set(tops).size, `width ${width}: lines did not stack — tops were ${tops.join(', ')}`).toBe(5);

        // Every card — its worker line and its long-named runner's step row included — stays
        // inside its own box, and the stacked lanes inside the shell.
        for (const each of Array.from(root.querySelectorAll<HTMLElement>('[data-testid="chunk-card"]'))) {
          expect(
            each.scrollWidth,
            `width ${width}: chunk card ${each.dataset['chunk']} overflows horizontally (${each.scrollWidth} > ${each.clientWidth})`,
          ).toBeLessThanOrEqual(each.clientWidth);
        }
        const lanes = Array.from(root.querySelectorAll<HTMLElement>('[data-testid^="lane-"]'));
        expect(lanes.length, `width ${width}: expected the three lanes`).toBe(3);
        const laneTops = lanes.map((lane) => lane.getBoundingClientRect().top);
        expect(new Set(laneTops).size, `width ${width}: lanes did not stack — tops were ${laneTops.join(', ')}`).toBe(3);
        expect(
          root.scrollWidth,
          `width ${width}: mobile shell overflows horizontally (${root.scrollWidth} > ${root.clientWidth})`,
        ).toBeLessThanOrEqual(root.clientWidth);
      } finally {
        root.remove();
        stub.restore();
        window.removeEventListener('error', onError);
        window.removeEventListener('unhandledrejection', onRejection);
      }

      expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
    });

    it(`renders a multi-paragraph ask on its own lines without overflowing at width ${width}`, async () => {
      const { fixture, stub } = await render(LONG_ASK);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 800);
        // Angular stability does not include the asynchronous runner → dashboard query fanout.
        // Wait for this fixture's actual ask before measuring its laid-out text.
        await vi.waitFor(() => {
          expect(root.querySelector('[data-testid="ask-row"] .q')?.textContent).toContain(LONG_ASK.items[0].question);
        }, { timeout: 5000 });
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const ask = root.querySelector<HTMLElement>('[data-testid="ask-row"] .q');
        const items = [...root.querySelectorAll<HTMLElement>('fleet-kit-divided-list.asks > ul > li')];
        expect(items).toHaveLength(2);
        items.forEach((item, i) => {
          expect(getComputedStyle(item).borderTopWidth).toBe(i ? '1px' : '0px');
          expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
          const row = item.querySelector<HTMLElement>('[data-testid="ask-row"]')!;
          expect(getComputedStyle(row).borderTopWidth).toBe('0px');
          expect(getComputedStyle(row).borderBottomWidth).toBe('0px');
        });
        expect(ask, `width ${width}: no ask text in the DOM`).not.toBeNull();
        expect(ask!.textContent).toBe(LONG_ASK.items[0].question);
        expect(ask!.getBoundingClientRect().height).toBeGreaterThan(0);

        // The preserved newlines have to produce real height — a collapsed render of this
        // question still wraps, so height alone is weak. Measuring the same element both
        // ways keeps width, font, and box identical, so the delta is the newlines alone.
        const preserved = ask!.offsetHeight;
        ask!.style.whiteSpace = 'normal';
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const collapsed = ask!.offsetHeight;
        ask!.style.whiteSpace = '';
        await new Promise((resolve) => requestAnimationFrame(resolve));
        expect(
          preserved,
          `width ${width}: ask rendered no taller than its own collapsed rendering (${preserved} vs ${collapsed}) — newlines were not preserved`,
        ).toBeGreaterThan(collapsed);

        // The long unbroken path must break rather than push the panel sideways.
        expect(
          ask!.scrollWidth,
          `width ${width}: ask text overflows horizontally (${ask!.scrollWidth} > ${ask!.clientWidth})`,
        ).toBeLessThanOrEqual(ask!.clientWidth);
        expect(
          root.scrollWidth,
          `width ${width}: mobile shell overflows horizontally (${root.scrollWidth} > ${root.clientWidth})`,
        ).toBeLessThanOrEqual(root.clientWidth);
      } finally {
        root.remove();
        stub.restore();
      }
    });
  }

  for (const width of WIDTHS) {
    for (const state of ['empty', 'error'] as const) {
      it(`keeps the stacked Chunks panel's ${state} line whole below its header at width ${width}`, async () => {
        const { fixture, stub } = await render();
        fixture.componentRef.setInput('machineChunks', []);
        fixture.componentRef.setInput('chunksTriadState', state);
        const root = fixture.nativeElement as HTMLElement;
        document.body.appendChild(root);
        await fixture.whenStable();

        try {
          await page.viewport(width, 800);
          await new Promise((resolve) => requestAnimationFrame(resolve));

          const pane = root.querySelector('[data-testid="chunks-pane"]')!;
          const line = pane.querySelector<HTMLElement>('fleet-kit-async-state .status')!;
          expect(line.textContent).toMatch(state === 'empty' ? /NO CHUNKS/ : /CHUNKS UNAVAILABLE/);
          const box = pane.getBoundingClientRect();
          const header = pane.querySelector('.p-hdr')!.getBoundingClientRect();
          const text = line.getBoundingClientRect();
          expect(text.height, `width ${width}: ${state} line has no height`).toBeGreaterThan(0);
          expect(text.top, `width ${width}: ${state} line overlaps the header`).toBeGreaterThanOrEqual(header.bottom);
          expect(text.bottom, `width ${width}: ${state} line clipped by the panel`).toBeLessThanOrEqual(box.bottom);
          expect(line.scrollWidth, `width ${width}: ${state} line overflows sideways`).toBeLessThanOrEqual(line.clientWidth + 1);
        } finally {
          root.remove();
          stub.restore();
        }
      });
    }
  }

  it('keeps every lane above the rail when the two outgrow the screen, scrolling instead of squeezing the chunks', async () => {
    const { fixture, stub } = await render(LONG_ASK);
    const root = fixture.nativeElement as HTMLElement;
    root.style.height = '400px';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(390, 800);
      await vi.waitFor(() => expect(root.querySelector('[data-testid="ask-row"]')).not.toBeNull(), { timeout: 5000 });
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const railTop = root.querySelector('app-board-rail')!.getBoundingClientRect().top;
      const pane = root.querySelector('[data-testid="chunks-pane"]')!.getBoundingClientRect();
      const lastLane = root.querySelector('[data-testid="lane-done"]')!.getBoundingClientRect();
      expect(lastLane.bottom).toBeLessThanOrEqual(pane.bottom);
      expect(pane.bottom).toBeLessThanOrEqual(railTop);

      const column = root.querySelector<HTMLElement>('.lpm-sections')!;
      expect(getComputedStyle(column).overflowY).toBe('auto');
      column.scrollTop = column.scrollHeight;
      const rail = root.querySelector('app-board-rail')!.getBoundingClientRect();
      expect(rail.top).toBeLessThan(railTop);
      expect(rail.bottom).toBeLessThanOrEqual(column.getBoundingClientRect().bottom);
    } finally {
      root.remove();
      stub.restore();
    }
  });

  for (const width of WIDTHS) {
    it(`draws the open chunk's back row as a bare full-width target with an inset focus ring at width ${width}`, async () => {
      await loadDesignTokens();
      const { fixture, stub } = await render();
      fixture.componentRef.setInput('selectedChunkLeases', [LEASE()]);
      await settle(fixture);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      const margin = document.body.style.margin;
      document.body.style.margin = '0';
      await fixture.whenStable();

      try {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const back = root.querySelector<HTMLButtonElement>('[data-testid="mobile-detail-back"]')!;
        expect(back.getBoundingClientRect().left).toBe(0);
        expect(back.getBoundingClientRect().width).toBe(width);
        const style = getComputedStyle(back);
        expect(style.padding).toBe('0px');
        expect(style.borderTopWidth).toBe('0px');
        expect(style.backgroundColor).toBe('rgba(0, 0, 0, 0)');
        expect(style.textAlign).toBe('left');
        expect(style.flexShrink).toBe('0');

        await userEvent.tab();
        expect(document.activeElement).toBe(back);
        const focused = getComputedStyle(back);
        expect(focused.outlineStyle).toBe('solid');
        expect(focused.outlineWidth).toBe('1px');
        expect(focused.outlineOffset).toBe('-1px');
        expect(focused.outlineColor).toBe(tokenColor('--cyan'));
      } finally {
        document.body.style.margin = margin;
        root.remove();
        stub.restore();
      }
    });
  }

  it("reads a running worker amber on its card, and a chunk waiting on an ask in the ask's own tone, at width 390", async () => {
    await loadDesignTokens();
    const { fixture, stub } = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(390, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const worker = root.querySelector<HTMLElement>('[data-testid="lane-progress"] [data-testid="worker-state"] .badge');
      const askStatus = root.querySelector<HTMLElement>('[data-testid="lane-needs"] [data-testid="chunk-status"]');
      expect(worker?.textContent?.trim()).toBe('RUNNING');
      expect(getComputedStyle(worker!).color).toBe(tokenColor('--amber'));
      expect(askStatus?.textContent?.trim()).toBe('WAITING · ASK');
      expect(getComputedStyle(askStatus!).color).not.toBe(getComputedStyle(worker!).color);
    } finally {
      root.remove();
      stub.restore();
    }
  });
});
