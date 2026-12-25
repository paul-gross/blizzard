import { provideZonelessChangeDetection } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  capacitiesView,
  hostRunnerView,
  type RequestClientStub,
  runnerDashboardView,
  runnerStatusView,
  settle,
  stubError,
  stubRunnerClient,
} from 'fleet/testing';

import { HostPanel } from './host-panel';

/** Two runners as the host reports them: one binding two workspaces, one held by its own brake. */

/** The wire bodies the stubbed transport answers, shaped by their fixture builders. */
type HostRunnerBody = ReturnType<typeof hostRunnerView>;

const RUNNERS: HostRunnerBody[] = [
  {
    runner_id: 'rn_1',
    name: 'r-claude',
    state: 'serving',
    served: true,
    halted_reasons: [],
    pause: { local: false, hub: false, effective: false, local_reason: null },
    throttle: null,
    bindings: [
      { project: 'console', workspace_id: 'workspace-web', agents: 4 },
      { project: 'ops', workspace_id: 'workspace-local', agents: 2 },
    ],
    agents_in_use: 3,
    max_agents: 6,
    start_failure: null,
  },
  {
    runner_id: 'rn_2',
    name: 'r-opencode',
    state: 'serving',
    served: true,
    halted_reasons: [],
    pause: { local: true, hub: false, effective: true, local_reason: 'OpenCode is not installed' },
    throttle: null,
    bindings: [{ project: 'winter', workspace_id: 'workspace-local', agents: 2 }],
    agents_in_use: 0,
    max_agents: 2,
    start_failure: null,
  },
];

const DASHBOARD_RN_1 = runnerDashboardView({
  runner: runnerStatusView({
    runner_id: 'rn_1',
    workspace_id: 'workspace-local',
    capacities: capacitiesView({
      used: 3,
      bindings: [
        { project: 'console', project_id: 'proj_console', workspace_id: 'workspace-web', agents: 4, used: 2, free: 2 },
        { project: 'ops', project_id: 'proj_ops', workspace_id: 'workspace-local', agents: 2, used: 1, free: 1 },
      ],
    }),
  }),
});

/** `rn_2`'s dashboard: its own brake holds it, as it reports, so its slot accounting names no binding in use. */
const DASHBOARD_RN_2 = runnerDashboardView({
  runner: { ...DASHBOARD_RN_1.runner, runner_id: 'rn_2',
    capacities: capacitiesView(),
    pause: { local: true, hub: false, effective: true, local_reason: 'OpenCode is not installed' },
  },
});

const ENVIRONMENTS = {
  workspaces: [
    {
      workspace_id: 'workspace-local',
      items: [
        { environment_id: 'e1', chunk_id: 'ch_1', held_since: '2026-10-19T19:07:23.047Z', held: true, runner_id: 'rn_1', project: 'ops' },
        { environment_id: 'e2', chunk_id: null, held_since: null, held: false, runner_id: null, project: null },
      ],
    },
  ],
};

let stub: RequestClientStub;

afterEach(() => stub.restore());

async function render(
  options: {
    runners?: () => { items: HostRunnerBody[] } | ReturnType<typeof stubError<502, { detail: string }>>;
    subscriptionsFail?: boolean;
    workspacesFail?: boolean;
    environmentsFail?: boolean;
    emptyPools?: boolean;
    emptyEnvironments?: boolean;
    holdPoolRead?: { read: 'workspaces' | 'environments'; until: Promise<void> };
    url?: string;
    /** The runners whose dashboard read fails. */
    dashboardsDown?: readonly string[];
  } = {},
): Promise<{ fixture: ComponentFixture<HostPanel>; el: HTMLElement }> {
  stub = stubRunnerClient({
    'GET /api/host/runners': () => (options.runners ? options.runners() : { items: RUNNERS }),
    'GET /api/host/subscriptions': () => options.subscriptionsFail ? stubError(502, { detail: 'down' }) : ({ items: [] }),
    'GET /api/host/workspaces': async () => {
      if (options.holdPoolRead?.read === 'workspaces') await options.holdPoolRead.until;
      return options.workspacesFail ? stubError(502, { detail: 'down' }) : { items: options.emptyPools ? [] : [{ workspace_id: 'workspace-local', max_environments: 2, revision: null, settings: {}, state: 'active' }] };
    },
    'GET /api/host/environments': async () => {
      if (options.holdPoolRead?.read === 'environments') await options.holdPoolRead.until;
      return options.environmentsFail ? stubError(502, { detail: 'down' }) : options.emptyPools || options.emptyEnvironments ? { workspaces: [] } : ENVIRONMENTS;
    },
    'GET /runners/{runner_id}/api/dashboard': (_request, { runner_id }) =>
      options.dashboardsDown?.includes(runner_id)
        ? stubError(502, { detail: 'down' })
        : runner_id === 'rn_2'
          ? DASHBOARD_RN_2
          : DASHBOARD_RN_1,
  });
  await TestBed.configureTestingModule({
    imports: [HostPanel],
    providers: [
      provideZonelessChangeDetection(),
      provideRouter([{ path: '**', children: [] }]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
    ],
  }).compileComponents();
  if (options.url) await TestBed.inject(Router).navigateByUrl(options.url);
  const fixture = TestBed.createComponent(HostPanel);
  await settle(fixture);
  return { fixture, el: fixture.nativeElement as HTMLElement };
}

const runnerNames = (el: HTMLElement): (string | undefined)[] =>
  Array.from(el.querySelectorAll('[data-testid="host-panel-runner-name"]')).map((name) => name.textContent?.replace(/\s+/g, ' ').trim());

/** Each binding line's accessible reading — its name, then its agents in use of those it declares. */
const bindingLines = (runner: Element): (string | null)[] =>
  Array.from(runner.querySelectorAll('[data-testid="host-panel-runner-binding"] [data-testid="slot-bar-gauge"]')).map((gauge) =>
    gauge.getAttribute('aria-label'),
  );

const unreachableLines = (el: HTMLElement): (string | undefined)[] =>
  Array.from(el.querySelectorAll('[data-testid="host-panel-unreachable"]')).map((line) => line.textContent?.trim());

describe('HostPanel', () => {
  it('lists every runner on the host under All, each with its brake', async () => {
    const { el } = await render();

    expect(runnerNames(el)).toEqual(['r-claude', 'r-opencode']);
    const [claude, opencode] = Array.from(el.querySelectorAll('[data-testid="host-panel-runner"]'));
    expect(claude.classList).not.toContain('paused');
    expect(opencode.classList).toContain('paused');
    expect(opencode.querySelector('[data-testid="host-panel-runner-local-paused"]')).not.toBeNull();
  });

  it("fills each binding's agents in use from the runner's own dashboard, the workspace beside a runner binding two", async () => {
    const { el } = await render();
    const [claude, opencode] = Array.from(el.querySelectorAll('[data-testid="host-panel-runner"]'));

    expect(bindingLines(claude)).toEqual(['console · workspace-web 2/4 agents', 'ops · workspace-local 1/2 agents']);
    // `rn_2`'s slot accounting names none of its bindings, so its one binding reads 0 in use.
    expect(bindingLines(opencode)).toEqual(['winter 0/2 agents']);
  });

  it('names the runner whose dashboard could not be read, and gives its bindings no count', async () => {
    const { el } = await render({ dashboardsDown: ['rn_2'] });
    const [claude, opencode] = Array.from(el.querySelectorAll('[data-testid="host-panel-runner"]'));

    expect(unreachableLines(el)).toEqual(['runner r-opencode unreachable — its status readings aren’t shown']);
    expect(bindingLines(claude)).toEqual(['console · workspace-web 2/4 agents', 'ops · workspace-local 1/2 agents']);
    const unread = opencode.querySelector('[data-testid="host-panel-runner-binding"]');
    expect(unread?.textContent?.trim()).toBe('winter');
    expect(unread?.querySelector('[data-testid="slot-bar-gauge"]')).toBeNull();
  });

  it('names every runner once no dashboard could be read, none of their readings shown', async () => {
    const { el } = await render({ dashboardsDown: ['rn_1', 'rn_2'] });

    expect(unreachableLines(el)).toEqual([
      'runner r-claude unreachable — its status readings aren’t shown',
      'runner r-opencode unreachable — its status readings aren’t shown',
    ]);
  });

  it('shows no retained reading once every dashboard fails after answering', async () => {
    const down: string[] = [];
    const { fixture, el } = await render({ dashboardsDown: down });
    const claude = () => el.querySelector('[data-testid="host-panel-runner"]')!;
    expect(bindingLines(claude())).toEqual(['console · workspace-web 2/4 agents', 'ops · workspace-local 1/2 agents']);

    down.push('rn_1', 'rn_2');
    await TestBed.inject(QueryClient).refetchQueries();
    await settle(fixture);

    expect(unreachableLines(el)).toEqual([
      'runner r-claude unreachable — its status readings aren’t shown',
      'runner r-opencode unreachable — its status readings aren’t shown',
    ]);
    expect(bindingLines(claude())).toEqual([]);
    expect(Array.from(claude().querySelectorAll('[data-testid="host-panel-runner-binding"]')).map((line) => line.textContent?.trim())).toEqual([
      'console · workspace-web',
      'ops · workspace-local',
    ]);
  });

  it('names only the unreachable runners the Runner filter leaves', async () => {
    const { el } = await render({ dashboardsDown: ['rn_2'], url: '/board?runner=r-claude' });

    expect(unreachableLines(el)).toEqual([]);
  });

  it('owes no unreachable line while every dashboard answers', async () => {
    const { el } = await render();

    expect(unreachableLines(el)).toEqual([]);
  });

  it('lists only the runner the Runner filter names', async () => {
    const { el } = await render({ url: '/board?runner=r-opencode' });

    expect(runnerNames(el)).toEqual(['r-opencode']);
  });

  it('says so when no runner matches the filter', async () => {
    const { el } = await render({ url: '/board?runner=gone' });

    expect(runnerNames(el)).toEqual([]);
    expect(el.querySelector('[data-testid="host-panel-runners"]')?.textContent).toContain('no runner matches the filter');
  });

  it("keeps the host's environments whole, one pool per workspace", async () => {
    const { el } = await render({ url: '/board?runner=r-opencode' });

    const pools = Array.from(el.querySelectorAll('[data-testid="host-panel-pool"]'));
    expect(pools.map((pool) => pool.getAttribute('data-workspace-id'))).toEqual(['workspace-local']);
  });

  it('says none declared when the host declares no subscription', async () => {
    const { el } = await render();

    expect(el.querySelector('[data-testid="host-panel-subscriptions"]')?.textContent).toContain('none declared');
  });

  it('keeps runners and pools visible when subscriptions fail', async () => {
    const { el } = await render({ subscriptionsFail: true });
    expect(el.querySelector('[data-testid="host-panel-subscriptions"]')?.textContent).toContain('SUBSCRIPTIONS UNAVAILABLE');
    expect(runnerNames(el)).toHaveLength(2);
    expect(el.querySelector('[data-testid="host-panel-pool"]')).not.toBeNull();
  });

  it.each(['workspacesFail', 'environmentsFail'] as const)('reports pool failure for %s without hiding other sections', async (failure) => {
    const { el } = await render({ [failure]: true });
    expect(el.querySelector('[data-testid="host-panel-environments"]')?.textContent).toContain('ENVIRONMENTS UNAVAILABLE');
    expect(el.querySelector('[data-testid="host-panel-subscriptions"]')?.textContent).toContain('none declared');
    expect(runnerNames(el)).toHaveLength(2);
  });

  it.each(['workspaces', 'environments'] as const)('waits for %s before claiming pools are empty', async (read) => {
    let release!: () => void;
    const until = new Promise<void>((resolve) => (release = resolve));
    const { fixture, el } = await render({ emptyPools: true, holdPoolRead: { read, until } });
    const section = el.querySelector('[data-testid="host-panel-environments"]')!;
    try {
      expect(section.textContent).toContain('LOADING');
      expect(section.textContent).not.toContain('none configured');
    } finally {
      release();
      await settle(fixture);
    }
    expect(section.textContent).toContain('none configured');
  });

  it('says none configured only when the derived pools are empty', async () => {
    const { el } = await render({ emptyPools: true });
    expect(el.querySelector('[data-testid="host-panel-environments"]')?.textContent).toContain('none configured');
  });

  it('shows a declared workspace even when no environments have been reported', async () => {
    const { el } = await render({ emptyEnvironments: true });
    expect(el.querySelector('[data-testid="host-panel-pool"]')?.getAttribute('data-workspace-id')).toBe('workspace-local');
    expect(el.querySelector('[data-testid="host-panel-environments"]')?.textContent).not.toContain('none configured');
  });

  it("reads HOST UNAVAILABLE once the host's runner list fails", async () => {
    const { el } = await render({ runners: () => stubError(502, { detail: 'down' }) });

    expect(el.textContent).toContain('HOST UNAVAILABLE');
    expect(el.querySelector('[data-testid="host-panel-runner"]')).toBeNull();
  });
});
