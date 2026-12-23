import { ChangeDetectionStrategy, Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import {
  gardenProposalCountsRowView,
  gardenProposalCountsView,
  gardenRoutineView,
  gardenSweepsView,
  gardenTrendView,
  type RequestClientStub,
  stubHubClient,
  settle,
} from 'fleet/testing';
import { defaultRoutineWindow, windowSince } from './routine-window';
import { FLEET_CLOCK } from 'fleet/core';
import {
  injectHubRoutineProposalCountsQuery,
  injectHubRoutineSweepsQuery,
  injectHubRoutineTrendQuery,
  injectHubRoutinesQuery,
  injectHubRoutinesAsScopeRoutinesQuery,
} from './routines.query';

@Component({
  selector: 'app-test-routines-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutinesQueryHost {
  readonly query = injectHubRoutinesQuery();
  readonly scopeRoutines = injectHubRoutinesAsScopeRoutinesQuery();
}

@Component({
  selector: 'app-test-routines-domain-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutinesDomainQueryHost {
  readonly query = injectHubRoutinesQuery();
}

@Component({
  selector: 'app-test-routine-trend-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineTrendQueryHost {
  readonly query = injectHubRoutineTrendQuery(
    () => ({ project: null, slug: 'nightly' }),
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-trend-of-winter-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineTrendOfWinterHost {
  readonly query = injectHubRoutineTrendQuery(
    () => ({ project: 'winter', slug: 'nightly' }),
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-counts-of-winter-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineCountsOfWinterHost {
  readonly query = injectHubRoutineProposalCountsQuery(
    () => ({ project: 'winter', slug: 'nightly' }),
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-sweeps-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineSweepsQueryHost {
  readonly query = injectHubRoutineSweepsQuery(
    () => 'rtn_1',
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-sweeps-disabled-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineSweepsDisabledQueryHost {
  readonly query = injectHubRoutineSweepsQuery(
    () => null,
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-proposal-counts-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineProposalCountsQueryHost {
  readonly query = injectHubRoutineProposalCountsQuery(
    () => ({ project: null, slug: 'nightly' }),
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-routine-proposal-counts-disabled-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestRoutineProposalCountsDisabledQueryHost {
  readonly query = injectHubRoutineProposalCountsQuery(
    () => null,
    () => defaultRoutineWindow(Date.UTC(2026, 0, 15)),
  );
}

@Component({
  selector: 'app-test-two-projects-routine-reads-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestTwoProjectsRoutineReadsHost {
  private readonly window = () => defaultRoutineWindow(Date.UTC(2026, 0, 15));
  readonly blizzardTrend = injectHubRoutineTrendQuery(() => ({ project: 'blizzard', slug: 'nightly' }), this.window);
  readonly winterTrend = injectHubRoutineTrendQuery(() => ({ project: 'winter', slug: 'nightly' }), this.window);
  readonly blizzardCounts = injectHubRoutineProposalCountsQuery(() => ({ project: 'blizzard', slug: 'nightly' }), this.window);
  readonly winterCounts = injectHubRoutineProposalCountsQuery(() => ({ project: 'winter', slug: 'nightly' }), this.window);
  readonly winterRoutines = injectHubRoutinesQuery(() => ({ project: 'winter' }));
  readonly tenantRoutines = injectHubRoutinesQuery(() => 'tenant');
}

/** The three windowed reads, as the routine detail pane wires them, over a clock a spec moves. */
@Component({
  selector: 'app-test-sliding-window-reads-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestSlidingWindowReadsHost {
  private readonly window = () => defaultRoutineWindow(Date.UTC(2026, 0, 15));
  readonly trend = injectHubRoutineTrendQuery(() => ({ project: 'blizzard', slug: 'nightly' }), this.window);
  readonly sweeps = injectHubRoutineSweepsQuery(() => 'rtn_1', this.window);
  readonly counts = injectHubRoutineProposalCountsQuery(() => ({ project: 'blizzard', slug: 'nightly' }), this.window);
}

describe('the windowed routine reads', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('slide the window to each fetch, leaving its end to the hub, so a re-read reaches later work under the same key', async () => {
    stub = stubHubClient({
      'GET /api/routines/trend': () => gardenTrendView({}),
      'GET /api/routines/{routine_id}/sweeps': () => gardenSweepsView({}),
      'GET /api/routines/proposal-counts': () => gardenProposalCountsView({ routine: 'nightly', rows: [] }),
    });
    let nowMs = Date.UTC(2026, 0, 15);
    const opened = nowMs;
    const queryClient = new QueryClient();
    TestBed.configureTestingModule({
      imports: [TestSlidingWindowReadsHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        { provide: FLEET_CLOCK, useValue: () => nowMs },
      ],
    });
    const fixture = TestBed.createComponent(TestSlidingWindowReadsHost);
    await settle(fixture);
    const cached = queryClient.getQueryCache().getAll().length;

    nowMs = opened + 60 * 60 * 1000;
    await queryClient.invalidateQueries({ queryKey: ['hub'] });
    await settle(fixture);

    for (const route of ['/api/routines/trend', '/api/routines/rtn_1/sweeps', '/api/routines/proposal-counts']) {
      const reads = stub.forRoute(route, 'GET').map((r) => new URLSearchParams(r.search));
      expect(reads.map((r) => r.get('since'))).toEqual([windowSince(opened, 28), windowSince(nowMs, 28)]);
      expect(reads.every((r) => !r.has('until'))).toBe(true);
    }
    expect(queryClient.getQueryCache().getAll()).toHaveLength(cached);
  });
});

describe('the routine list read', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('reads the routine list off GET /api/routines', async () => {
    stub = stubHubClient({
      'GET /api/routines': () => [
        gardenRoutineView({ routine_id: 'rtn_1', name: 'nightly', slug: 'nightly', graph_name: 'garden', revision: null }),
      ],
    });
    TestBed.configureTestingModule({
      imports: [TestRoutinesQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutinesQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toHaveLength(1);
    expect(fixture.componentInstance.scopeRoutines.data()).toMatchObject([{ routineId: 'rtn_1', slug: 'nightly' }]);
    expect(stub.forRoute('/api/routines', 'GET')).toHaveLength(1);
  });
});

describe('injectHubRoutinesQuery', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('selects the routine list through the translator', async () => {
    stub = stubHubClient({
      'GET /api/routines': () => [gardenRoutineView({ routine_id: 'rtn_1', name: 'nightly', graph_name: 'garden' })],
    });
    TestBed.configureTestingModule({
      imports: [TestRoutinesDomainQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutinesDomainQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toMatchObject([{ id: 'rtn_1', slug: 'nightly', graph: 'garden' }]);
  });
});

describe('injectHubRoutineTrendQuery', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('reads the trend off GET /api/routines/trend', async () => {
    stub = stubHubClient({
      'GET /api/routines/trend': () => gardenTrendView({ until: '2026-01-15T00:00:00Z' }),
    });
    TestBed.configureTestingModule({
      imports: [TestRoutineTrendQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutineTrendQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toEqual({ periods: [] });
    expect(stub.forRoute('/api/routines/trend', 'GET')).toHaveLength(1);
  });
});

describe('a routine named on All', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it("reads the trend inside the routine's own project, with no lens", async () => {
    stub = stubHubClient({ 'GET /api/routines/trend': () => gardenTrendView({ until: '2026-01-15T00:00:00Z' }) });
    TestBed.configureTestingModule({
      imports: [TestRoutineTrendOfWinterHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    await settle(TestBed.createComponent(TestRoutineTrendOfWinterHost));

    const [call] = stub.forRoute('/api/routines/trend', 'GET');
    expect(call.search).toContain('routine=nightly');
    expect(call.search).toContain('project=winter');
  });

  it("reads the proposal counts inside the routine's own project, with no lens", async () => {
    stub = stubHubClient({
      'GET /api/routines/proposal-counts': () =>
        gardenProposalCountsView({ until: '2026-01-15T00:00:00Z', routine: 'nightly', rows: [] }),
    });
    TestBed.configureTestingModule({
      imports: [TestRoutineCountsOfWinterHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    await settle(TestBed.createComponent(TestRoutineCountsOfWinterHost));

    const [call] = stub.forRoute('/api/routines/proposal-counts', 'GET');
    expect(call.search).toContain('project=winter');
  });
});

describe('an explicit project in a routine read', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it("rides the query key, so two projects' same-slug reads keep their own cache entries", async () => {
    stub = stubHubClient({
      'GET /api/routines/trend': () => gardenTrendView({ until: '2026-01-15T00:00:00Z' }),
      'GET /api/routines/proposal-counts': () => gardenProposalCountsView({ until: '2026-01-15T00:00:00Z', routine: 'nightly', rows: [] }),
      'GET /api/projects/{project}/routines': () => [gardenRoutineView({ routine_id: 'rt_w', name: 'nightly', project_slug: 'winter' })],
      'GET /api/routines': () => [],
    });
    const queryClient = new QueryClient();
    TestBed.configureTestingModule({
      imports: [TestTwoProjectsRoutineReadsHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(queryClient)],
    });
    const fixture = TestBed.createComponent(TestTwoProjectsRoutineReadsHost);
    await settle(fixture);

    const projectsOf = (path: string) =>
      stub.forRoute(path, 'GET').map((call) => new URLSearchParams(call.search).get('project')).sort();
    expect(projectsOf('/api/routines/trend')).toEqual(['blizzard', 'winter']);
    expect(projectsOf('/api/routines/proposal-counts')).toEqual(['blizzard', 'winter']);
    expect(stub.forRoute('/api/projects/winter/routines', 'GET')).toHaveLength(1);
    expect(stub.forRoute('/api/routines', 'GET')).toHaveLength(1);

    const keys = queryClient.getQueryCache().getAll().map((q) => q.queryKey);
    const projectParts = (head: readonly unknown[]) =>
      keys
        .filter((key) => head.every((part, i) => key[i] === part))
        .map((key) => (key[key.length - 1] as { project: string | null }).project)
        .sort();
    expect(projectParts(['hub', 'routines'])).toEqual([null, 'winter']);
    expect(keys.filter((key) => key.some((part) => part === 'nightly')).map((key) => key[key.length - 1])).toEqual(
      expect.arrayContaining([{ project: 'blizzard' }, { project: 'winter' }]),
    );
    expect(keys.filter((key) => key.some((part) => part === 'nightly'))).toHaveLength(4);
  });
});

describe('injectHubRoutineSweepsQuery', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('reads the sweeps off GET /api/routines/{routine_id}/sweeps', async () => {
    stub = stubHubClient({
      'GET /api/routines/{routine_id}/sweeps': () => gardenSweepsView({ until: '2026-01-15T00:00:00Z' }),
    });
    TestBed.configureTestingModule({
      imports: [TestRoutineSweepsQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutineSweepsQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toEqual({ lastSwept: [], measurements: [] });
    expect(stub.forRoute('/api/routines/rtn_1/sweeps', 'GET')).toHaveLength(1);
  });

  it('stays disabled while no routine id is selected', async () => {
    stub = stubHubClient({});
    TestBed.configureTestingModule({
      imports: [TestRoutineSweepsDisabledQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutineSweepsDisabledQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.isPending()).toBe(true);
    expect(stub.requests).toHaveLength(0);
  });
});

describe('injectHubRoutineProposalCountsQuery', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('reads the counts off GET /api/routines/proposal-counts', async () => {
    stub = stubHubClient({
      'GET /api/routines/proposal-counts': () =>
        gardenProposalCountsView({
          until: '2026-01-15T00:00:00Z',
          routine: 'nightly',
          rows: [gardenProposalCountsRowView({ open: 2, passed: 1, accepted_with_item: 3, created: 6 })],
        }),
    });
    TestBed.configureTestingModule({
      imports: [TestRoutineProposalCountsQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutineProposalCountsQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()?.rows).toMatchObject([{ proposalClass: 'stale-docstring', acceptedWithItem: 3 }]);
    const calls = stub.forRoute('/api/routines/proposal-counts', 'GET');
    expect(calls).toHaveLength(1);
  });

  it('stays disabled while no routine is selected', async () => {
    stub = stubHubClient({});
    TestBed.configureTestingModule({
      imports: [TestRoutineProposalCountsDisabledQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestRoutineProposalCountsDisabledQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.isPending()).toBe(true);
    expect(stub.requests).toHaveLength(0);
  });
});
