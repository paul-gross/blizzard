import type { RunnerDashboard } from '../../core/panel-reads.model';
import { pauseState } from '../../core/pause-state.builders';
import { dashboardStatus, hubConnectivity, identityVerdict, runnerStatus } from '../../core/runner-status.builders';
import type { FleetSummary, IdentityVerdict, KnownIdentityState, RunnerStatus } from '../../core/runner-status.domain';
import { hubSummary, latestFleetSummary } from './hub-panel.model';

function entry(
  runnerId: string,
  runner: Partial<Omit<RunnerStatus, 'hub'>> & { hub?: Partial<RunnerStatus['hub']> } = {},
  fleet: FleetSummary | null = null,
): RunnerDashboard {
  const { hub, ...rest } = runner;
  return {
    owner: { runnerId, name: runnerId.replace('rn_', 'r'), label: runnerId.replace('rn_', 'r') },
    dashboard: dashboardStatus({
      fleet_summary: fleet,
      runner: runnerStatus({
        runner_id: runnerId,
        workspace_id: 'ws',
        pause: pauseState(),
        hub: hubConnectivity({ endpoint: 'http://hub.example', ...hub }),
        ...rest,
      }),
    }),
  };
}

const FLEET = (ready: number): FleetSummary => ({ ready, running: 2, waiting: 1, needs: 0 });

describe('hubSummary', () => {
  it('is null before any dashboard lands', () => {
    expect(hubSummary([])).toBeNull();
  });

  it("folds every runner's link into one reading off the first runner's hub", () => {
    const summary = hubSummary([
      entry('rn_1', { hub: { last_contact_at: '2026-07-16T11:00:00.000Z', buffer_depth: 2 } }),
      entry('rn_2', { hub: { endpoint: 'http://other.example', last_contact_at: '2026-07-16T11:05:00.000Z', buffer_depth: 3 } }),
    ]);

    expect(summary).toEqual({
      endpoint: 'http://hub.example',
      reachable: 2,
      total: 2,
      lastContactAt: '2026-07-16T11:05:00.000Z',
      buffered: 5,
      issues: [],
    });
  });

  it('has no contact before any runner made one', () => {
    expect(hubSummary([entry('rn_1')])?.lastContactAt).toBeNull();
  });

  it('counts the runners reaching the hub and names each one that cannot', () => {
    const summary = hubSummary([entry('rn_1'), entry('rn_2', { hub: { reachable: false } })]);

    expect(summary?.reachable).toBe(1);
    expect(summary?.total).toBe(2);
    expect(summary?.issues).toEqual([{ key: 'rn_2:link', runner: 'r2', text: 'cannot reach the hub', title: 'http://hub.example', tone: 'stale' }]);
  });

  it('counts an unread runner once, never as reaching the hub, with or without an earlier answer', () => {
    const unanswered = hubSummary([entry('rn_1')], ['rn_2']);
    expect([unanswered?.reachable, unanswered?.total]).toEqual([1, 2]);

    const stale = hubSummary([entry('rn_1'), entry('rn_2')], ['rn_2']);
    expect([stale?.reachable, stale?.total]).toEqual([1, 2]);
  });

  it('words each identity problem for the operator, the remedy on hover', () => {
    const KNOWN: readonly string[] = ['unchecked', 'matched', 'mismatched', 'refused', 'not_held', 'tenant_differs', 'version_refused'];
    const identity = (state: string, extra: Partial<IdentityVerdict> = {}) =>
      identityVerdict({
        state: KNOWN.includes(state) ? (state as KnownIdentityState) : { kind: 'unknown', raw: state },
        reset_command: 'reset it',
        ...extra,
      });
    const summary = hubSummary([
      entry('rn_1', { identity: identity('mismatched', { token_runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3' }) }),
      entry('rn_2', { identity: identity('refused', { reason: 'token revoked' }) }),
      entry('rn_3', { identity: identity('not_held', { reason: 'held elsewhere' }) }),
      entry('rn_4', { identity: identity('tenant_differs') }),
      entry('rn_5', { identity: identity('matched') }),
      entry('rn_6', { identity: identity('version_refused', { reason: 'too old' }) }),
      entry('rn_7', { identity: identity('quarantined') }),
    ]);

    expect(summary?.issues).toEqual([
      { key: 'rn_1:identity', runner: 'r1', text: 'refusing — its token belongs to R-ABF3', title: 'reset it', tone: 'needs' },
      { key: 'rn_2:identity', runner: 'r2', text: 'the hub refuses its token', title: 'token revoked — reset it', tone: 'needs' },
      { key: 'rn_3:identity', runner: 'r3', text: 'halted — not held by its host', title: 'held elsewhere', tone: 'needs' },
      { key: 'rn_4:identity', runner: 'r4', text: "halted — tenant differs from its host's", title: null, tone: 'needs' },
      { key: 'rn_6:identity', runner: 'r6', text: 'the hub refuses its version', title: 'too old', tone: 'needs' },
      { key: 'rn_7:identity', runner: 'r7', text: 'quarantined', title: null, tone: 'idle' },
    ]);
  });

  it('names each routing conflict, claiming nothing', () => {
    const summary = hubSummary([
      entry('rn_1', { routing_conflicts: [{ project_id: 'proj_1', entries: ['blizzard', 'bz'] }] }),
    ]);

    expect(summary?.issues).toEqual([
      { key: 'rn_1:conflict:proj_1', runner: 'r1', text: 'blizzard, bz name one project — claiming nothing', title: 'proj_1', tone: 'needs' },
    ]);
  });
});

describe('latestFleetSummary', () => {
  it('is null while no runner carries the counts', () => {
    expect(latestFleetSummary([])).toBeNull();
    expect(latestFleetSummary([entry('rn_1')])).toBeNull();
  });

  it('reads the first runner whose read carries them', () => {
    const fleet = FLEET(4);
    expect(latestFleetSummary([entry('rn_1'), entry('rn_2', {}, fleet), entry('rn_3', {}, FLEET(9))])).toBe(fleet);
  });

  it('passes over the earlier counts of a runner that is now unread', () => {
    const fleet = FLEET(4);
    expect(latestFleetSummary([entry('rn_1', {}, FLEET(9)), entry('rn_2', {}, fleet)], ['rn_1'])).toBe(fleet);
    expect(latestFleetSummary([entry('rn_1', {}, FLEET(9))], ['rn_1'])).toBeNull();
  });
});
