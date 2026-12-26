import { provideZonelessChangeDetection } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { type RequestClientStub, hostRunnerView, runnerDashboardView, runnerAskView, settle, stubError, stubRunnerClient } from 'fleet/testing';
import { vi } from 'vitest';

import { LocalAsks } from './app-asks';

/** One item as the runner's dashboard body carries it. */
type Wire = ReturnType<typeof runnerAskView>;

let stub: RequestClientStub | undefined;

afterEach(() => stub?.restore());

/** A serving runner on the host, as `GET /api/host/runners` lists it. */
function hostRunner(runnerId: string, name: string) {
  return hostRunnerView({ runner_id: runnerId, name, bindings: [{ project: 'p', workspace_id: 'ws', agents: 4 }], max_agents: 4 });
}

/** A full `DashboardView` body, `asks.items` set to `asks` and every other section
 * its empty default — `LocalAsks` reads off each runner's shared `/runners/<id>/api/dashboard`
 * poll, not a `/api/asks` route of its own. */
function dashboardBody(asks: readonly Wire[]) {
  return runnerDashboardView({ asks: { items: [...asks] } });
}

/** Render `LocalAsks` over a host serving `rn_1` (`r1`) with `asks` open on it, and — given
 * `otherAsks` — `rn_2` (`r2`) with those open on it. */
async function render(
  asks: readonly Wire[],
  otherAsks?: readonly Wire[],
): Promise<{ el: HTMLElement; fixture: ComponentFixture<LocalAsks> }> {
  const runners = [hostRunner('rn_1', 'r1'), ...(otherAsks ? [hostRunner('rn_2', 'r2')] : [])];
  stub = stubRunnerClient({
    'GET /api/host/runners': () => ({ items: runners }),
    'GET /api/host/environments': () => ({ workspaces: [] }),
    'GET /runners/{runner_id}/api/dashboard': (_request, { runner_id }) =>
      dashboardBody(runner_id === 'rn_1' ? asks : (otherAsks ?? [])),
    'GET /runners/{runner_id}/api/leases': () => ({ items: [] }),
  });
  await TestBed.configureTestingModule({
    imports: [LocalAsks],
    providers: [
      provideZonelessChangeDetection(),
      provideRouter([]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
    ],
  }).compileComponents();
  const fixture = TestBed.createComponent(LocalAsks);
  await settle(fixture);
  return { el: fixture.nativeElement as HTMLElement, fixture };
}

const ASK = runnerAskView({
  question_id: 'q-1',
  chunk_id: 'ch_01ABC',
  lease_id: 'lease-1',
  session_id: null,
  question: 'Proceed with the migration?',
  asked_at: '2026-07-16T11:59:30.000Z',
  harness_id: null,
  options: [],
  project_id: null,
});

describe('LocalAsks', () => {
  it('renders an open ask with its chunk ref and question text', async () => {
    const { el } = await render([ASK]);

    const row = el.querySelector('[data-testid="ask-row"]');
    expect(row?.getAttribute('data-question-id')).toBe('q-1');
    expect(row?.querySelector('.q')?.textContent).toBe('Proceed with the migration?');
    expect(row?.querySelector('.chunk')?.textContent?.trim().length).toBeGreaterThan(0);
    expect(row?.querySelector('a.chunk')?.getAttribute('href')).toBe(`/board/chunk/${ASK.chunk_id}`);
    expect(el.textContent).not.toContain('blizzard hub');
  });

  it('merges every serving runner’s open asks, each row naming the runner it is open on', async () => {
    const { el } = await render([ASK], [{ ...ASK, question_id: 'q-2', chunk_id: 'ch_02DEF', question: 'Ship it?' }]);

    const rows = Array.from(el.querySelectorAll('[data-testid="ask-row"]'));
    expect(rows.map((row) => row.getAttribute('data-question-id'))).toEqual(['q-1', 'q-2']);
    expect(rows.map((row) => row.querySelector('[data-testid="ask-runner"]')?.textContent)).toEqual(['r1', 'r2']);
    expect(rows.map((row) => row.querySelector('a.chunk')?.getAttribute('href'))).toEqual([`/board/chunk/${ASK.chunk_id}`, '/board/chunk/ch_02DEF']);
  });

  it('renders the empty state when there are no open asks', async () => {
    const { el } = await render([]);

    expect(el.querySelector('[data-testid="asks-empty"]')).not.toBeNull();
  });

  describe('asked-for ticking', () => {
    afterEach(() => vi.restoreAllMocks());

    // `shouldAdvanceTime` keeps settle()'s macrotask resolvable while the ticking
    // interval is driven by advanceTimersByTimeAsync — the wait is a jump, not a
    // real second spent in the gating job.
    it('re-renders asked-for at least once a second with no new data', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const dateNow = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-07-16T12:00:00.000Z'));
        const { fixture } = await render([ASK]);
        const el = fixture.nativeElement as HTMLElement;
        expect(el.querySelector('.asked')?.textContent).toContain('30s');

        dateNow.mockReturnValue(Date.parse('2026-07-16T12:01:00.000Z'));
        await vi.advanceTimersByTimeAsync(1_100);
        fixture.detectChanges();

        expect(el.querySelector('.asked')?.textContent).toContain('1m');
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe('with one of the host’s runners unreachable', () => {
    /** Render `LocalAsks` over `rn_1` (`r1`) and `rn_2` (`r2`), each with one ask open; `rn_2`'s dashboard answers 503
     * while its `down` flag holds. */
    async function renderWithDown(down: { rn_1?: boolean; rn_2: boolean }) {
      stub = stubRunnerClient({
        'GET /api/host/runners': () => ({ items: [hostRunner('rn_1', 'r1'), hostRunner('rn_2', 'r2')] }),
        'GET /api/host/environments': () => ({ workspaces: [] }),
        'GET /runners/{runner_id}/api/dashboard': (_request, { runner_id }) =>
          down[runner_id as 'rn_1' | 'rn_2']
            ? stubError(503, { detail: 'runner unreachable' })
            : dashboardBody([{ ...ASK, question_id: `q-of-${runner_id}` }]),
        'GET /runners/{runner_id}/api/leases': () => ({ items: [] }),
      });
      await TestBed.configureTestingModule({
        imports: [LocalAsks],
        providers: [
          provideZonelessChangeDetection(),
          provideRouter([]),
          provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        ],
      }).compileComponents();
      const fixture = TestBed.createComponent(LocalAsks);
      await settle(fixture);
      return { el: fixture.nativeElement as HTMLElement, fixture };
    }

    function notices(el: HTMLElement): string[] {
      return [...el.querySelectorAll('[data-testid="asks-unreachable"]')].map((line) => line.textContent?.trim() ?? '');
    }

    it('names the runner whose asks are not shown beside the others’ rows', async () => {
      const { el } = await renderWithDown({ rn_2: true });

      expect([...el.querySelectorAll('[data-testid="ask-row"]')].map((row) => row.getAttribute('data-question-id'))).toEqual(['q-of-rn_1']);
      expect(notices(el)).toEqual(['runner r2 unreachable — its asks aren’t shown']);
    });

    it('flags the runner’s earlier asks as possibly stale once its read fails after answering', async () => {
      const down = { rn_2: false };
      const { el, fixture } = await renderWithDown(down);
      expect(notices(el)).toEqual([]);

      down.rn_2 = true;
      await TestBed.inject(QueryClient).refetchQueries();
      await settle(fixture);

      expect([...el.querySelectorAll('[data-testid="ask-row"]')]).toHaveLength(2);
      expect(notices(el)).toEqual(['runner r2 unreachable — its asks may be stale']);
    });

    it('says no runner’s asks are shown once every read fails after answering, beside ASKS UNAVAILABLE', async () => {
      const down = { rn_1: false, rn_2: false };
      const { el, fixture } = await renderWithDown(down);

      down.rn_1 = true;
      down.rn_2 = true;
      await TestBed.inject(QueryClient).refetchQueries();
      await settle(fixture);

      expect(el.querySelector('[data-testid="ask-row"]')).toBeNull();
      expect(el.textContent).toContain('ASKS UNAVAILABLE');
      expect(notices(el)).toEqual(['runner r1 unreachable — its asks aren’t shown', 'runner r2 unreachable — its asks aren’t shown']);
    });
  });
});
