import type { SubscriptionPace } from 'fleet/host';

import type { HostCard, HostGroups } from './host-rows.model';
import type { ConsolidatedSubscription } from '../core/subscriptions.domain';
import { agentGauges, consolidateLines, envGauges, railVm, subscriptionLines } from './runner-rail.model';
import type { RunnerRow } from './runner-rows.model';

/** A fixed reading of the clock for lines whose age the test does not judge. */
const NOW_MS = Date.parse('2026-07-16T12:10:00.000Z');

const card = (id: string, workspaces: { capacity: number | null; inUse: number }[]): HostCard =>
  ({
    hostId: id,
    hostName: `${id}-name`,
    subscriptionPaces: [],
    workspaces: workspaces.map((ws, i) => ({ workspaceId: `${id}-ws${i}`, flag: null, environments: [], ...ws })),
  }) as unknown as HostCard;

const row = (id: string, over: Partial<RunnerRow> = {}): RunnerRow =>
  ({
    runner_id: id,
    runner_name: `${id}-name`,
    online: true,
    hub_paused: false,
    locally_paused: false,
    workspace_id: null,
    connection: 'online' as const,
    used: 0,
    env_capacity: null,
    bindingLines: [],
    subscriptionPaces: [],
    ...over,
  }) as unknown as RunnerRow;

const binding = (project: string, agentsInUse: number) => ({
  project,
  workspaceId: 'w',
  agentsInUse,
  unreported: false,
});

const groups = (cards: HostGroups<RunnerRow>['cards'], hostless: RunnerRow[] = []): HostGroups<RunnerRow> => ({ cards, hostless });

describe('envGauges', () => {
  it('draws one gauge per host workspace, then one per host-less pool, each named for its workspace', () => {
    const gauges = envGauges(
      groups([{ card: card('h1', [{ capacity: 3, inUse: 2 }, { capacity: 2, inUse: 0 }]), rows: [] }], [
        row('solo', { env_capacity: 4, used: 1, workspace_id: 'ws-solo' }),
      ]),
    );

    expect(gauges).toEqual([
      { name: 'h1-ws0', used: 2, total: 3 },
      { name: 'h1-ws1', used: 0, total: 2 },
      { name: 'ws-solo', used: 1, total: 4 },
    ]);
  });

  it('names a pool with no workspace id for its host, or a host-less one for its runner', () => {
    const nameless = { ...card('h1', []), workspaces: [{ workspaceId: null, capacity: 1, inUse: 0, flag: null, environments: [] }] } as HostCard;

    expect(envGauges(groups([{ card: nameless, rows: [] }], [row('solo', { env_capacity: 2 })])).map((g) => g.name)).toEqual([
      'h1-name',
      'solo-name',
    ]);
  });

  it('draws no gauge for a pool reporting a null or zero capacity', () => {
    const gauges = envGauges(
      groups([{ card: card('h1', [{ capacity: null, inUse: 5 }, { capacity: 0, inUse: 0 }, { capacity: 2, inUse: 1 }]), rows: [] }], [
        row('old', { env_capacity: null, used: 3 }),
      ]),
    );

    expect(gauges).toEqual([{ name: 'h1-ws2', used: 1, total: 2 }]);
  });

  it('does not draw a hosted runner’s own capacity, which its host workspaces already carry', () => {
    const hosted = row('rn', { env_capacity: 8, used: 4 });

    expect(envGauges(groups([{ card: card('h1', [{ capacity: 2, inUse: 1 }]), rows: [hosted] }]))).toEqual([
      { name: 'h1-ws0', used: 1, total: 2 },
    ]);
  });
});

describe('agentGauges', () => {
  it('draws one gauge — the agents busy across its bindings of the runner’s count', () => {
    expect(agentGauges(row('r', { agents: 3, bindingLines: [binding('blizzard', 2), binding('winter', 0)] }))).toEqual([
      { name: 'agents', used: 2, total: 3 },
    ]);
  });

  it('is empty for a runner declaring no bindings', () => {
    expect(agentGauges(row('r'))).toEqual([]);
  });

  it('is empty for a runner that registered no count, however many bindings it lists', () => {
    expect(agentGauges(row('r', { bindingLines: [binding('p', 0)] }))).toEqual([]);
  });
});

describe('railVm', () => {
  it('gauges a runner against the count it registered, not its bindings', () => {
    const a = row('a', { agents: 2, bindingLines: [binding('p', 1), binding('q', 1)] });
    const vm = railVm(groups([], [a]), [], NOW_MS);

    expect(vm.rows.map((entry) => entry.agents)).toEqual([[{ name: 'agents', used: 2, total: 2 }]]);
  });


  it('lists hosted runners in card order, then the host-less, each with its agents', () => {
    const a = row('a', { agents: 1, bindingLines: [binding('p', 0)] });
    const b = row('b');
    const vm = railVm(groups([{ card: card('h1', [{ capacity: 1, inUse: 0 }]), rows: [a] }], [b]), [], NOW_MS);

    expect(vm.rows.map((entry) => entry.row.runner_id)).toEqual(['a', 'b']);
    expect(vm.rows.map((entry) => entry.fleetId)).toEqual(['h1', 'b']);
    expect(vm.rows.map((entry) => entry.agents)).toEqual([[{ name: 'agents', used: 0, total: 1 }], []]);
    expect(vm.subscriptions).toEqual([]);
  });
});

describe('railVm groups', () => {
  it('groups each host its runners and env strips in card order, the host-less in a trailing unhosted group', () => {
    const a = row('a');
    const b = row('b');
    const solo = row('solo', { env_capacity: 2, workspace_id: 'ws-solo' });
    const vm = railVm(
      groups(
        [
          { card: card('h1', [{ capacity: 3, inUse: 1 }]), rows: [a] },
          { card: card('h2', []), rows: [b] },
        ],
        [solo],
      ),
      [],
      NOW_MS,
    );

    expect(vm.groups.map((g) => [g.key, g.label, g.hostId, g.rows.map((r) => r.row.runner_id), g.envs.map((e) => e.name)])).toEqual([
      ['host:h1', 'h1-name', 'h1', ['a'], ['h1-ws0']],
      ['host:h2', 'h2-name', 'h2', ['b'], []],
      ['unhosted', 'unhosted', null, ['solo'], ['ws-solo']],
    ]);
  });

  it('drops a host with neither runners nor env strips, keeps one with only strips, and adds no unhosted group without host-less runners', () => {
    const vm = railVm(
      groups([
        { card: card('empty', [{ capacity: null, inUse: 0 }]), rows: [] },
        { card: card('strips', [{ capacity: 2, inUse: 0 }]), rows: [] },
      ]),
      [],
      NOW_MS,
    );

    expect(vm.groups.map((g) => g.key)).toEqual(['host:strips']);
  });
});

const pace = (slug: string, over: Partial<SubscriptionPace> = {}): SubscriptionPace => ({
  slug,
  name: `${slug}-name`,
  paceBars: [
    { window: '5h', utilizationPct: 62, elapsedPct: 70 },
    { window: '7d', utilizationPct: 80, elapsedPct: 41 },
  ],
  condition: null,
  sampledAt: '2026-07-16T12:00:00.000Z',
  refreshedLabel: null,
  freshness: 'fresh',
  missReason: null,
  ...over,
});

const withPaces = (id: string, paces: SubscriptionPace[]): HostCard => ({ ...card(id, []), subscriptionPaces: paces }) as HostCard;

describe('subscriptionLines', () => {
  it("carries each window's figures for the pace bar to draw", () => {
    const [line] = subscriptionLines(groups([{ card: withPaces('h1', [pace('claude')]), rows: [] }]));

    expect(line.state).toBe('paced');
    expect(line.windows).toEqual([
      { window: '5h', utilizationPct: 62, elapsedPct: 70 },
      { window: '7d', utilizationPct: 80, elapsedPct: 41 },
    ]);
  });

  it('lists a subscription once per host and per host-less runner, each reading its own sample', () => {
    const lines = subscriptionLines(
      groups(
        [
          { card: withPaces('h1', [pace('claude', { sampledAt: '2026-07-16T11:00:00.000Z' }), pace('gpt')]), rows: [] },
          { card: withPaces('h2', [pace('claude', { sampledAt: '2026-07-16T11:30:00.000Z', freshness: 'stale' })]), rows: [] },
        ],
        [row('solo', { subscriptionPaces: [pace('gemini'), pace('claude', { sampledAt: null })] })],
      ),
    );

    expect(lines.map((l) => l.slug)).toEqual(['claude', 'gpt', 'claude', 'gemini', 'claude']);
    expect(new Set(lines.map((l) => l.key)).size).toBe(5);
    expect(lines.map((l) => l.stale)).toEqual([false, false, true, false, false]);
    expect(subscriptionLines(groups([{ card: withPaces('h1', [pace('c', { refreshedTag: '[50s]' }), pace('n')]), rows: [] }])).map((l) => l.age)).toEqual([
      '[50s]',
      null,
    ]);
  });

  it("keeps one host's lapsed login from outranking another host's healthy reading of the same slug", () => {
    const lapsed = pace('claude', { condition: 'credential_lapsed' as const, sampledAt: '2026-07-16T10:00:00.000Z' });
    const good = pace('claude', { sampledAt: '2026-07-16T12:00:00.000Z' });

    const lines = subscriptionLines(groups([lapsed, good].map((p, i) => ({ card: withPaces(`h${i}`, [p]), rows: [] }))));
    expect(lines.map((l) => [l.hostName, l.state])).toEqual([
      ['h0-name', 'lapsed'],
      ['h1-name', 'paced'],
    ]);
  });

  it('reads a lapsed credential as lapsed, and no sample or no windows as unsampled', () => {
    const lines = subscriptionLines(
      groups([
        {
          card: withPaces('h1', [
            pace('lapsed', { condition: 'credential_lapsed' as const }),
            pace('never', { sampledAt: null, paceBars: [] }),
            pace('empty', { paceBars: [] }),
          ]),
          rows: [],
        },
      ]),
    );

    expect(lines.map((l) => [l.state, l.windows.length])).toEqual([
      ['lapsed', 0],
      ['unsampled', 0],
      ['unsampled', 0],
    ]);
  });
});

const entry = (runnerCount: number, ...members: [hostId: string | null, runnerId: string | null, slug: string][]): ConsolidatedSubscription => ({
  fingerprint: 'fp',
  members: members.map(([hostId, runnerId, slug]) => ({ hostId, hostName: hostId === null ? null : `${hostId}-name`, runnerId, slug })),
  runnerCount,
  sampledAt: null,
  windows: [],
  lapsed: false,
});

describe('consolidateLines', () => {
  const lines = () =>
    subscriptionLines(
      groups(
        [
          { card: withPaces('h1', [pace('claude'), pace('gpt')]), rows: [] },
          { card: withPaces('h2', [pace('claude')]), rows: [] },
        ],
        [row('solo', { subscriptionPaces: [pace('claude')] })],
      ),
    );

  it('folds every member of one consolidated subscription into its first line, naming the runners and hosts spending it', () => {
    const out = consolidateLines(lines(), [entry(3, ['h1', null, 'claude'], ['h2', null, 'claude'], [null, 'solo', 'claude'])], NOW_MS);

    expect(out.map((l) => [l.slug, l.name, l.hostName, l.key])).toEqual([
      ['claude', 'claude-name (3)', 'h1-name, h2-name', 'host:h1\u0000claude'],
      ['gpt', 'gpt-name', 'h1-name', 'host:h1\u0000gpt'],
    ]);
  });

  it("draws the hub's own pick of the reading, not the first member's, when the first member is lapsed and a later one fresh", () => {
    const nowMs = Date.parse('2026-07-16T12:10:00.000Z');
    const lapsedFirst = subscriptionLines(
      groups([
        { card: withPaces('h1', [pace('claude', { condition: 'credential_lapsed', paceBars: [] })]), rows: [] },
        { card: withPaces('h2', [pace('claude')]), rows: [] },
      ]),
    );
    const fresh = {
      ...entry(2, ['h1', null, 'claude'], ['h2', null, 'claude']),
      sampledAt: '2026-07-16T12:05:00.000Z',
      windows: [{ window: '5h', utilization_pct: 30, resets_at: '2026-07-16T14:10:00.000Z', window_seconds: 18000 }],
    };

    const [line] = consolidateLines(lapsedFirst, [fresh], nowMs);

    expect(lapsedFirst[0].state).toBe('lapsed');
    expect(line.state).toBe('paced');
    expect(line.windows).toEqual([{ window: '5h', utilizationPct: 30, elapsedPct: 60 }]);
    expect(line.stale).toBe(false);
    expect(line.hostName).toBe('h1-name, h2-name');
  });

  it('reads lapsed when every member of the entry has lapsed', () => {
    const [line] = consolidateLines(lines(), [{ ...entry(2, ['h1', null, 'claude'], ['h2', null, 'claude']), lapsed: true }], NOW_MS);

    expect(line.state).toBe('lapsed');
  });

  it('leaves the name bare when one runner spends it, and keeps a line no entry claims as it is', () => {
    const out = consolidateLines(lines(), [entry(1, ['h2', null, 'claude'])], NOW_MS);

    expect(out.map((l) => l.name)).toEqual(['claude-name', 'gpt-name', 'claude-name', 'claude-name']);
    expect(out).toEqual(lines());
  });

  it('keeps every line when nothing is consolidated, and ignores a member naming neither host nor runner', () => {
    expect(consolidateLines(lines(), [], NOW_MS)).toEqual(lines());
    expect(consolidateLines(lines(), [entry(2, [null, null, 'claude'])], NOW_MS)).toEqual(lines());
  });

  it('folds through railVm with the consolidated subscriptions it is handed', () => {
    const vm = railVm(
      groups([
        { card: withPaces('h1', [pace('claude')]), rows: [row('a')] },
        { card: withPaces('h2', [pace('claude')]), rows: [row('b')] },
      ]),
      [entry(2, ['h1', null, 'claude'], ['h2', null, 'claude'])],
      NOW_MS,
    );

    expect(vm.subscriptions.map((l) => l.name)).toEqual(['claude-name (2)']);
  });
});
