import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter, type ParamMap } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { FLEET_CLOCK } from 'fleet/core';
import {
  OPERATOR_ME_RESPONSE,
  gardenGraphSummaryView,
  gardenMeasurementReadingView,
  gardenProposalCountsRowView,
  gardenProposalCountsView,
  gardenRoutineView,
  gardenScopeSweepView,
  gardenSweepsView,
  gardenTrendPeriodView,
  gardenTrendView,
  graphNodeView,
  graphView,
  runRowView,
  settle,
  stubError,
  stubHubClient,
  type RequestClientStub,
} from 'fleet/testing';
import { BehaviorSubject } from 'rxjs';
import { vi } from 'vitest';

import { GardeningRoutineDetail } from './gardening-routine-detail';

/** A read-only identity — every permission `OPERATOR_ME_RESPONSE` carries except
 * `routine:edit` — the default for tests unconcerned with the panel's gated
 * retire/enable controls (`gardening-scope-detail.spec.ts`'s own
 * `VIEWER_ME_RESPONSE`). */
const VIEWER_ME_RESPONSE: typeof OPERATOR_ME_RESPONSE = {
  ...OPERATOR_ME_RESPONSE,
  permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'routine:edit'),
};

const ROUTINE = gardenRoutineView({
  routine_id: 'rtn_1',
  name: 'Nightly sweep',
  slug: 'nightly',
  graph_name: 'garden-routine',
  default_scope_slug: 'blizzard',
  default_model: ['claude-sonnet-5'],
  default_effort: 'medium',
  created_at: '2026-01-01T00:00:00Z',
});

const EFFECTIVE_GRAPH_SUMMARY = gardenGraphSummaryView();

const GRAPH_DETAIL = graphView({
  graph_id: 'gr_1',
  name: 'garden-routine',
  entry_node_id: 'nd_1',
  enabled: true,
  nodes: [graphNodeView({ node_id: 'nd_1', name: 'survey', prompt: 'Survey the repo.' })],
  edges: [],
});

const SWEEPS = gardenSweepsView({
  routine_name: 'nightly',
  last_swept: [
    gardenScopeSweepView({ finding_set_id: 'fins_1', produced_at: '2026-01-10T00:00:00Z', revisions: { blizzard: 'abc123' } }),
    gardenScopeSweepView({ scope_slug: 'never-swept' }),
  ],
  measurements: [gardenMeasurementReadingView({ measurement: '3 findings' })],
});

const TREND = gardenTrendView({
  routine_name: 'nightly',
  periods: [gardenTrendPeriodView({ created: 2, outflow: 1 })],
  age: { boundary: '2026-01-01T00:00:00Z', recent: 2, older: 0, unattributed: 0 },
});

const PROPOSAL_COUNTS = gardenProposalCountsView({
  routine: 'nightly',
  rows: [gardenProposalCountsRowView({ open: 2, passed: 1, accepted_with_item: 3, created: 6 })],
});

type HubRoutes = Parameters<typeof stubHubClient>[0];

/**
 * Exercises the `/gardening/routines` detail child — the selected routine's
 * record, its related scopes, its read-only strategy, its three
 * health readings, and the Run trigger that opens the run dialog. The list beside
 * it, its blocked marking, and the selection's own route wiring are
 * `gardening-routines-page.spec.ts`'s.
 */
describe('GardeningRoutineDetail', () => {
  let stub: RequestClientStub;
  let paramMap$: BehaviorSubject<ParamMap>;

  afterEach(() => stub?.restore());

  async function render(
    opts: {
      routines?: ReturnType<typeof gardenRoutineView>[];
      graphs?: ReturnType<typeof gardenGraphSummaryView>[];
      me?: typeof OPERATOR_ME_RESPONSE;
      routes?: HubRoutes;
      params?: Record<string, string>;
    } = {},
  ) {
    const routines = opts.routines ?? [ROUTINE];
    const graphs = opts.graphs ?? [EFFECTIVE_GRAPH_SUMMARY];
    const me = opts.me ?? VIEWER_ME_RESPONSE;
    stub = stubHubClient({
      'GET /api/routines': () => routines,
      'GET /api/graphs': () => graphs,
      'GET /api/graphs/{graph_id}': () => GRAPH_DETAIL,
      'GET /api/routines/{routine_id}/sweeps': () => SWEEPS,
      'GET /api/routines/{routine_id}/scopes': () => ['blizzard'],
      'GET /api/routines/trend': () => TREND,
      'GET /api/routines/proposal-counts': () => PROPOSAL_COUNTS,
      // The gardening run dialog's own baselines read, fired only once its Run trigger opens it.
      'GET /api/routines/{routine_id}/baselines': () => [],
      // The run dialog's own scope picker (`gardening-run-dialog.ts`) injects
      // `injectHubScopesQuery` independently of this pane.
      'GET /api/scopes': () => [],
      'GET /api/runs': () => [],
      'GET /api/urgencies': () => ({ urgencies: [] }),
      'GET /api/me': () => me,
      'POST /api/routines/{routine_id}/retire': (_request, { routine_id }) =>
        gardenRoutineView({ ...ROUTINE, routine_id, retired: true }),
      'POST /api/routines/{routine_id}/enable': (_request, { routine_id }) => gardenRoutineView({ ...ROUTINE, routine_id }),
      'PATCH /api/routines/{routine_id}': () => gardenRoutineView({ ...ROUTINE, graph_name: 'garden-delta' }),
      ...opts.routes,
    });
    paramMap$ = new BehaviorSubject(convertToParamMap(opts.params ?? {}));
    await TestBed.configureTestingModule({
      imports: [GardeningRoutineDetail],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([]),
        { provide: ActivatedRoute, useValue: { paramMap: paramMap$ } },
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(GardeningRoutineDetail);
    await settle(fixture, 12);
    return fixture;
  }

  it('cuts the trend read’s window from FLEET_CLOCK, 28 days back, leaving its end to the hub', async () => {
    const nowMs = Date.UTC(2026, 6, 16, 12, 0, 0);
    TestBed.overrideProvider(FLEET_CLOCK, { useValue: () => nowMs });
    await render({ params: { routineSlug: 'nightly' } });

    const search = stub.forRoute('/api/routines/trend', 'GET').map((r) => r.search).join('\n');
    expect(search).toContain(`since=${encodeURIComponent(new Date(nowMs - 28 * 24 * 60 * 60 * 1000).toISOString())}`);
    expect(search).not.toContain('until=');
  });

  it('resolves the routine by its slug, reads its trend and proposal counts by slug, and shows its display name', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-record"] h3')?.textContent).toBe('Nightly sweep');
    expect(stub.forRoute('/api/routines/trend', 'GET').map((r) => r.search).join('\n')).toContain('routine=nightly');
    expect(stub.forRoute('/api/routines/proposal-counts', 'GET').map((r) => r.search).join('\n')).toContain(
      'routine=nightly',
    );
  });

  it("reads the trend and proposal counts inside the routine's own project, whatever the lens", async () => {
    await render({
      params: { routineSlug: 'nightly' },
      routines: [gardenRoutineView({ ...ROUTINE, project_id: 'proj_w', project_slug: 'winter', project_name: 'Winter' })],
    });

    expect(stub.forRoute('/api/routines/trend', 'GET').map((r) => r.search).join('\n')).toContain('project=winter');
    expect(stub.forRoute('/api/routines/proposal-counts', 'GET').map((r) => r.search).join('\n')).toContain(
      'project=winter',
    );
  });

  it('never resolves a routine by its display name', async () => {
    const fixture = await render({ params: { routineSlug: 'Nightly sweep' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-record"]')).toBeNull();
  });

  it("lists the routine's recent runs, matched by the slug each run carries", async () => {
    const run = runRowView({
      chunk_id: 'ch_1',
      routine_name: 'nightly',
      scope_slug: 'blizzard',
      mode: 'full',
      minted_at: '2026-01-10T00:00:00Z',
      outcome: 'done',
      escalation: null,
      delivered: [],
    });
    const fixture = await render({
      params: { routineSlug: 'nightly' },
      routes: { 'GET /api/runs': () => [run, { ...run, chunk_id: 'ch_2', routine_name: 'Nightly sweep' }] },
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelectorAll('[data-testid^="gardening-routine-recent-run-"]')).toHaveLength(1);
    expect(el.querySelector('[data-testid="gardening-routine-recent-run-ch_2"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-routine-fact-runs"]')).toBeNull();
  });

  it('shows its own empty state on the bare child route, selecting nothing', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-empty"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-routine-record"]')).toBeNull();
  });

  it('a routineSlug param naming an unknown routine resolves to the empty state, not a stale panel', async () => {
    const fixture = await render({ params: { routineSlug: 'ghost' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-empty"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-routine-record"]')).toBeNull();
  });

  it('renders the proposal counts panel between the Routine and Activity panels once a routine is selected', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const panel = el.querySelector('[data-testid="gardening-routine-proposal-counts-panel"]');
    expect(panel?.tagName.toLowerCase()).toBe('fleet-kit-panel');
    expect(panel?.textContent).toContain('stale-docstring');
    const order = [
      'gardening-routine-panel',
      'gardening-routine-proposal-counts-panel',
      'gardening-routine-runtime',
      'gardening-routine-strategy-panel',
    ].map((testid) => el.querySelector(`[data-testid="${testid}"]`)!);
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('renders no proposal counts panel while nothing is selected', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-proposal-counts-panel"]')).toBeNull();
  });

  it('renders no field absent from RoutineView, on no field the hub does not store', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const record = el.querySelector('[data-testid="gardening-routine-panel"]');
    expect(record?.textContent).toContain('Nightly sweep');
    expect(record?.textContent).toContain('garden-routine');
    expect(record?.textContent).toContain('blizzard');
    expect(record?.textContent).toContain('claude-sonnet-5');
    expect(record?.textContent).toContain('medium');
  });

  it('names the chore keeping the routine off the routine read', async () => {
    const fixture = await render({
      params: { routineSlug: 'nightly' },
      routines: [
        gardenRoutineView({
          ...ROUTINE,
          kept_by: [
            { cadence_slug: 'evening', cadence_name: 'Evening', chore_key: 'nightly', next_moment: null },
            { cadence_slug: 'weekly', cadence_name: 'Weekly', chore_key: 'deep', next_moment: null },
          ],
        }),
      ],
    });
    const el = fixture.nativeElement as HTMLElement;

    const fact = el.querySelector('[data-testid="gardening-routine-fact-kept-by"]');
    expect(fact?.textContent).toContain('Evening');
    expect(fact?.textContent).toContain('chore nightly');
    expect(fact?.textContent).toContain('Weekly');
    expect(fact?.textContent).toContain('chore deep');
  });

  it('says no cadence keeps a routine no chore names', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-kept-by-none"]')?.textContent).toContain(
      'No cadence keeps it — it runs when started.',
    );
  });

  it('shows a relation error rather than an empty answer', async () => {
    const fixture = await render({
      params: { routineSlug: 'nightly' },
      routes: { 'GET /api/routines/{routine_id}/scopes': () => stubError(500, { detail: 'unavailable' }) },
    });
    const section = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-routine-scopes"]');
    expect(section?.textContent).toContain('Related scopes unavailable.');
    expect(section?.textContent).not.toContain('No scope is related');
  });

  it('lists the related scopes, marking the routine default', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const section = el.querySelector('[data-testid="gardening-routine-scopes"]');
    expect(section?.textContent).toContain('blizzard');
    expect(section?.querySelector('[data-testid="gardening-routine-scope-default"]')).toBeTruthy();
  });

  it('renders the strategy as read-only prose with no edit affordance beyond the Run trigger', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const strategy = el.querySelector('[data-testid="gardening-routine-strategy"]');
    expect(strategy?.textContent).toContain('Survey the repo.');
    // The Run trigger is this pane's only interactive control — nothing inside the
    // strategy/trend/measurement/last-swept blocks themselves edits anything.
    expect(el.querySelectorAll('button, input, textarea, select, [contenteditable]')).toHaveLength(1);
  });

  it('renders inflow, outflow, and reopened, distinguished from each other', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const facts = el.querySelector('[data-testid="gardening-routine-trend-facts"]');
    const dds = Array.from(facts?.querySelectorAll('dd') ?? []).map((d) => d.textContent);
    expect(dds).toEqual(['2', '1', '0', '0']);
  });

  it('renders the measurement series as text', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-measurements"]')?.textContent).toContain(
      '3 findings',
    );
  });

  it('keys last-swept on routine and scope, and marks a never-swept scope distinctly from a stale sweep', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const swept = el.querySelector('[data-testid="gardening-routine-last-swept-blizzard"]');
    expect(swept?.textContent).toContain('abc123');
    const never = el.querySelector('[data-testid="gardening-routine-last-swept-never-swept"]');
    expect(never?.querySelector('[data-testid="gardening-routine-last-swept-never"]')?.textContent).toBe('never');
  });

  it('says a routine whose graph has no effective mint is blocked, and offers no run', async () => {
    const fixture = await render({ graphs: [], params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    const blocked = el.querySelector('[data-testid="gardening-routine-blocked"]');
    expect(blocked?.textContent).toContain('Blocked');
    expect(blocked?.textContent).toContain('garden-routine');
    // The strategy is the routine's own definition, so it stays readable while blocked —
    // only the Run action is withheld.
    expect(el.querySelector('[data-testid="gardening-routine-strategy"]')).not.toBeNull();
    expect(el.querySelectorAll('button[data-testid*="run"]')).toHaveLength(0);
  });

  it('names no CLI verb anywhere — the Run trigger is the whole affordance', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.textContent).not.toContain('hub routine run');
    expect(el.textContent).not.toContain('hub routine get');
    expect(el.textContent).not.toContain('hub routine trend');
    expect(el.textContent).not.toContain('hub routine sweeps');
  });

  it('opens the run dialog off the panel Run trigger, and closing it tears the dialog down', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-run-dialog"]')).toBeNull();

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-run"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="run-dialog-title"]')?.textContent).toContain('Nightly sweep');

    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-cancel"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-run-dialog"]')).toBeNull();
  });

  // --- Lifecycle: retire/enable, `GardeningScopeDetail`'s own shape --

  it('shows no lifecycle control for a read-only identity', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-retire"]')).toBeNull();
  });

  it('shows the lifecycle control for an identity with routine:edit alone', async () => {
    const fixture = await render({ me: { ...OPERATOR_ME_RESPONSE, permissions: ['fleet:view', 'routine:edit'] }, params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-retire"]')).toBeTruthy();
  });

  it('retires a routine through POST /api/routines/{id}/retire once confirmed', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-panel-retire"]')?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1/retire', 'POST')).toHaveLength(1);
  });

  it('hides Run once a retired routine reads back, and offers Re-enable instead of Retire', async () => {
    const fixture = await render({
      routines: [{ ...ROUTINE, retired: true }],
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-run"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-routine-retired-notice"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="gardening-routine-panel-enable"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-routine-panel-retire"]')).toBeNull();
  });

  it('leaves another routine’s Retire enabled while one routine’s Retire is pending, and re-disables on re-select', async () => {
    const OTHER_ROUTINE = { ...ROUTINE, routine_id: 'rtn_2', slug: 'weekly', name: 'weekly' };
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      routines: [ROUTINE, OTHER_ROUTINE],
      params: { routineSlug: 'nightly' },
      routes: {
        'GET /api/routines/{routine_id}/sweeps': (_request, { routine_id }) =>
          routine_id === 'rtn_2' ? { ...SWEEPS, routine_name: 'weekly' } : SWEEPS,
        'GET /api/routines/{routine_id}/scopes': (_request, { routine_id }) => (routine_id === 'rtn_2' ? [] : ['blizzard']),
      },
    });
    vi.spyOn(TestBed.inject(QueryClient), 'invalidateQueries').mockReturnValue(new Promise<void>(() => undefined));
    const el = fixture.nativeElement as HTMLElement;
    const retire = () => el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-panel-retire"]');
    const tick = async (): Promise<void> => {
      for (let i = 0; i < 4; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 0));
        fixture.detectChanges();
      }
    };

    retire()?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await tick();
    expect(retire()?.disabled).toBe(true);

    paramMap$.next(convertToParamMap({ routineSlug: 'weekly' }));
    await tick();
    expect(retire()?.disabled).toBe(false);

    paramMap$.next(convertToParamMap({ routineSlug: 'nightly' }));
    await tick();
    expect(retire()?.disabled).toBe(true);
  });

  it('renders the retired override while Retire is pending, reverting to the real state on rejection', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: { 'POST /api/routines/{routine_id}/retire': () => stubError(404, { detail: 'unknown routine rtn_1' }) },
    });
    const el = fixture.nativeElement as HTMLElement;
    const queryClient = TestBed.inject(QueryClient);
    let resolveInvalidate!: () => void;
    vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
      new Promise<void>((resolve) => (resolveInvalidate = resolve)),
    );

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-panel-retire"]')?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();

    expect(el.querySelector('[data-testid="gardening-routine-panel-state"]')?.textContent?.trim()).toBe('retired');
    expect(el.querySelector('[data-testid="gardening-routine-run"]')).toBeNull();
    // The control choice stays keyed off the real, unoverridden `retired` — the
    // routine is still enabled until the mutation settles, so Retire (not
    // Re-enable) is what the next click must fire.
    expect(el.querySelector('[data-testid="gardening-routine-panel-retire"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-routine-panel-enable"]')).toBeNull();

    resolveInvalidate();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-routine-panel-state"]')?.textContent?.trim()).toBe('enabled');
    expect(el.querySelector('[data-testid="gardening-routine-panel-error"]')?.textContent).toContain(
      'unknown routine rtn_1',
    );
  });

  const open = async (testid: string, el: HTMLElement, fixture: { whenStable(): Promise<unknown> }) => {
    el.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click();
    await fixture.whenStable();
  };
  const typeGraph = async (el: HTMLElement, fixture: { whenStable(): Promise<unknown> }, value: string) => {
    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-routine-panel-graph-input"]')!;
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await fixture.whenStable();
  };

  it('submits an edited graph through PATCH /api/routines/{id}, against the revision it was read at', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: { 'PATCH /api/routines/{routine_id}': () => ({ ...ROUTINE, graph_name: 'garden-delta' }) },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, ' garden-delta ');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')?.click();
    await settle(fixture);

    const calls = stub.forRoute('/api/routines/rtn_1', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({ graph_name: 'garden-delta' });
    expect(calls[0].headers['if-match']).toBe('1');
  });

  it('shows the required error and sends nothing for a blank graph', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, '');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')?.click();
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1', 'PATCH')).toHaveLength(0);
    expect(el.querySelector('[data-testid="gardening-routine-panel-graph-input"]')!.closest('fleet-kit-field')?.textContent?.toLowerCase()).toContain('required');
  });

  it('closes the field and sends nothing for a save that changes nothing', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')?.click();
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1', 'PATCH')).toHaveLength(0);
    expect(el.querySelector('[data-testid="gardening-routine-panel-graph-input"]')).toBeNull();
  });

  it('lands a refusal on the graph field and keeps what was typed', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: {
        'PATCH /api/routines/{routine_id}': () =>
          stubError(422, { type: 'urn:blizzard:problem:routine-definition-invalid', detail: 'no graph is named nope' }),
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, 'nope');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')?.click();
    await settle(fixture);

    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-routine-panel-graph-input"]')!;
    expect(input.value).toBe('nope');
    expect(el.querySelector('[data-testid="gardening-routine-panel-graph-input"]')!.closest('fleet-kit-field')?.textContent).toContain('no graph is named nope');
    expect(document.activeElement).toBe(input);
  });

  it('keeps the baseline across a refetch: a stale edit is refused at form level, with the original revision, once', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: {
        'PATCH /api/routines/{routine_id}': () =>
          stubError(409, { type: 'urn:blizzard:problem:revision-conflict', detail: 'the routine changed since it was read' }),
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, 'garden-delta');
    await TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'routines'] });
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')?.click();
    await settle(fixture);

    const calls = stub.forRoute('/api/routines/rtn_1', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].headers['if-match']).toBe('1');
    expect(el.querySelector('[data-testid="gardening-routine-edit-line"]')?.textContent).toContain('changed since it was read');
    expect(el.querySelector<HTMLInputElement>('[data-testid="gardening-routine-panel-graph-input"]')!.value).toBe('garden-delta');
  });

  it('sends a refused edit again unchanged, and reopens it with no old refusal', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: { 'PATCH /api/routines/{routine_id}': () => stubError(409, { detail: 'edit refused' }) },
    });
    const el = fixture.nativeElement as HTMLElement;
    const q = (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    const click = async (testid: string) => {
      q(testid)!.click();
      await settle(fixture);
    };

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, 'garden-delta');
    await click('gardening-routine-edit-save');
    expect(q('gardening-routine-edit-line')?.textContent).toContain('edit refused');
    await click('gardening-routine-edit-save');
    expect(stub.forRoute('/api/routines/rtn_1', 'PATCH')).toHaveLength(2);
    expect(q('gardening-routine-edit-line')?.textContent).toContain('edit refused');

    await click('gardening-routine-edit-cancel');
    await open('gardening-routine-panel-edit', el, fixture);
    q('gardening-routine-panel-graph-input')!.dispatchEvent(new Event('blur'));
    await settle(fixture);
    expect(q('gardening-routine-edit-line')).toBeNull();
  });

  it('ignores Escape while an edit is saving, so its refusal shows in the dialog still open', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: {
        'PATCH /api/routines/{routine_id}': async () => {
          await held;
          return stubError(409, { type: 'urn:blizzard:problem:revision-conflict', detail: 'the routine changed since it was read' });
        },
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, 'garden-delta');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')!.click();
    fixture.detectChanges();
    el.querySelector('[data-testid="gardening-routine-edit-dialog"]')!
      .dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="gardening-routine-edit-dialog"]')).not.toBeNull();

    release();
    await settle(fixture);
    expect(el.querySelector('[data-testid="gardening-routine-edit-line"]')?.textContent).toContain('changed since it was read');
    expect(el.querySelector<HTMLInputElement>('[data-testid="gardening-routine-panel-graph-input"]')!.value).toBe('garden-delta');
  });

  it('keeps a late refusal of the previous routine\'s save off the edit opened on the next routine', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      routines: [ROUTINE, { ...ROUTINE, routine_id: 'rtn_2', slug: 'weekly', name: 'weekly' }],
      params: { routineSlug: 'nightly' },
      routes: {
        'PATCH /api/routines/{routine_id}': async () => {
          await held;
          return stubError(409, { detail: 'edit refused' });
        },
      },
    });
    const el = fixture.nativeElement as HTMLElement;
    const q = (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    const tick = async (): Promise<void> => {
      for (let i = 0; i < 8; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 0));
        fixture.detectChanges();
      }
    };

    await open('gardening-routine-panel-edit', el, fixture);
    await typeGraph(el, fixture, 'garden-delta');
    q('gardening-routine-edit-save')!.click();
    await tick();
    paramMap$.next(convertToParamMap({ routineSlug: 'weekly' }));
    await tick();
    q('gardening-routine-panel-edit')!.click();
    await tick();
    q('gardening-routine-panel-graph-input')!.dispatchEvent(new Event('blur'));

    release();
    await settle(fixture);
    expect(q('gardening-routine-edit-dialog')).not.toBeNull();
    expect(q('gardening-routine-edit-line')).toBeNull();
  });

  it('edits the default urgency, sending only that field', async () => {
    const normal = {
      urgency_id: 'n', slug: 'normal', name: 'Normal', default: true, retired: false,
      color: '#888888', emoji: null, icon: null, place: 0, revision: 1,
      open_chunks: 0, created_at: '2026-01-01T00:00:00Z', created_by: 'operator',
      retire_refusal: 'is_default' as const,
    };
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: {
        'GET /api/urgencies': () =>
          ({
            urgencies: [
              normal,
              { ...normal, urgency_id: 'u', slug: 'urgent', name: 'Urgent', default: false },
              { ...normal, urgency_id: 'r', slug: 'retired', name: 'Retired', default: false, retired: true },
            ],
          }),
        'PATCH /api/routines/{routine_id}': () => ({ ...ROUTINE, default_urgency: 'urgent' }),
      },
    });
    const el = fixture.nativeElement as HTMLElement;
    await settle(fixture);

    await open('gardening-routine-panel-edit', el, fixture);
    await open('gardening-routine-urgency-select', el, fixture);
    expect([...document.body.querySelectorAll<HTMLElement>('[role="option"]')].map((o) => o.textContent?.trim())).not.toContain('Retired');
    [...document.body.querySelectorAll<HTMLElement>('[role="option"]')].find((o) => o.textContent?.trim() === 'Urgent')!.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-edit-save"]')!.click();
    await settle(fixture);

    const calls = stub.forRoute('/api/routines/rtn_1', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({ default_urgency: 'urgent' });
    expect(calls[0].headers['if-match']).toBe('1');
  });

  it('offers no Edit for a routine the hub serves no revision for', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      routines: [{ ...ROUTINE, revision: null }],
      params: { routineSlug: 'nightly' },
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-edit"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-routine-panel-retire"]')).toBeTruthy();
  });

  it.each([{ verb: 'retire', retired: false }, { verb: 'enable', retired: true }])('sends $verb against the revision captured when the confirmation opened, not the one read at confirm', async ({ verb, retired }) => {
    let revision = 1;
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { routineSlug: 'nightly' },
      routes: {
        'GET /api/routines': () => [{ ...ROUTINE, retired, revision }],
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open(`gardening-routine-panel-${verb}`, el, fixture);
    revision = 2;
    await TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'routines'] });
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await settle(fixture);

    expect(stub.forRoute(`/api/routines/rtn_1/${verb}`, 'POST')[0].headers['if-match']).toBe('1');
  });

  it('sends nothing when another routine is selected under an open confirmation', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      routines: [ROUTINE, { ...ROUTINE, routine_id: 'rtn_2', slug: 'weekly', name: 'weekly' }],
      params: { routineSlug: 'nightly' },
    });
    const el = fixture.nativeElement as HTMLElement;

    await open('gardening-routine-panel-retire', el, fixture);
    paramMap$.next(convertToParamMap({ routineSlug: 'weekly' }));
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')!.click();
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1/retire', 'POST')).toHaveLength(0);
    expect(stub.forRoute('/api/routines/rtn_2/retire', 'POST')).toHaveLength(0);
  });

  it('withholds Edit from an identity without routine:edit', async () => {
    const fixture = await render({ params: { routineSlug: 'nightly' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-panel-edit"]')).toBeNull();
  });
});
