import { BILLED_ZERO_VAR, expect, PRICES, pricedChunk, pricedProfile, runnerTest as test, seedSyntheticSpend, stepUntil } from '../../harness/fixtures';
import type { Clock, RunnerHost, RunnerHosts } from '../../harness/fixtures';

// A dollar budget throttles a runner below its ceiling: one stepped host, one runner spending a priced worker's estimate
// and configuring a budget. A runner whose spend stands at its budget is declined, so the hub shows it declining on
// `budget` and no lease is minted, and it carries on as that spend ages out of the trailing window; a runner that spends
// through its budget to its ceiling trips the ceiling's local pause, which stays on after the spend has aged out.

const RUNNER = 'runner-local';
// A priced worker turn estimates about $0.8, and a build spends two (spawn and judgement): both thresholds sit under that total, the budget the lower.
const BUDGET_USD = 0.5;
const CEILING_USD = 1;
// Seconds the trailing window spans; spend ages out of it only by the clock, which the test moves past it.
const WINDOW_SECONDS = 3600;
const WINDOW_HOURS = WINDOW_SECONDS / 3600;
const PASSES = 600;

test.use({ clockMode: 'controlled' });

function pricedHost(runnerHosts: RunnerHosts, withCeiling: boolean) {
  return runnerHosts.create({
    runnerConfig: pricedProfile({
      throttle: { budget: { usd: BUDGET_USD, window_hours: WINDOW_HOURS } },
      cost: withCeiling ? { runner_ceiling_usd: CEILING_USD, window_hours: WINDOW_HOURS } : undefined,
    }),
    runnerEnv: { [BILLED_ZERO_VAR]: '1' },
    runnerModelPrices: PRICES,
    runnerSampling: true,
  });
}

/** Moves the clock past the trailing window and reads the runner's own throttle once: the budget lever admits. */
async function budgetAdmits(host: RunnerHost, clock: Clock): Promise<void> {
  await clock.advance(WINDOW_SECONDS + 1);
  await host.step();
  const runner = host.runners[RUNNER]!;
  const lever = (await runner.status()).body.throttle?.levers.find((entry) => entry.name === 'budget');
  expect(lever?.admits, host.logTail()).toBe(true);
}

test('test_a_runner_at_its_budget_waits_for_its_spend_to_age_out_then_carries_on', async ({ mockHub, runnerHosts, clock }) => {
  const host = await pricedHost(runnerHosts, false);
  const runner = host.runners[RUNNER]!;
  const fleet = mockHub.fleetOf(host, RUNNER);
  const declining = async () => ((await fleet.get(`/api/fleet/runners/${runner.runnerId}`)).body.declining as { lever_kind: string }[]).map((entry) => entry.lever_kind);

  // The sampled subscription the runner spends.
  await host.stepHost();
  expect((await host.api.subscriptions()).body.items.find((item) => item.slug === 'anthropic')).toBeDefined();

  // A first chunk spends past the budget.
  const first = (await mockHub.seed.chunk(pricedChunk({ review: false }))).body.chunk_id;
  const spent = await stepUntil(
    host,
    async () => (await runner.leases()).body.items.find((item) => item.chunk_id === first),
    (lease) => lease !== undefined,
    { stallPasses: PASSES },
  );
  await stepUntil(host, async () => (await runner.leaseUsage(spent!.lease_id)).body.items.length, (count) => count > 0, { stallPasses: PASSES });
  // An hour's jump reaps a live worker as stalled, so the clock moves only once the spending lease has closed.
  await stepUntil(host, async () => (await runner.leases()).body.items.find((item) => item.lease_id === spent!.lease_id)?.state, (state) => state === 'closed', { stallPasses: PASSES });

  // The spend stands inside the window: the runner is declined on the budget and mints no lease.
  const second = (await mockHub.seed.chunk(pricedChunk({ review: false }))).body.chunk_id;
  await stepUntil(host, declining, (levers) => levers.length === 1 && levers[0] === 'budget', { stallPasses: PASSES });
  expect((await runner.leases()).body.items.filter((item) => item.chunk_id === second)).toEqual([]);

  // The spend ages out of the window: the budget admits again and the runner carries on.
  await budgetAdmits(host, clock);
  await stepUntil(host, async () => (await runner.leases()).body.items.some((item) => item.chunk_id === second), Boolean, { stallPasses: PASSES });
  await stepUntil(host, declining, (levers) => levers.length === 0, { stallPasses: PASSES });
});

test('a live budget edit admits waiting work on the next passes', async ({ mockHub, runnerHosts }) => {
  const host = await pricedHost(runnerHosts, false);
  const runner = host.runners[RUNNER]!;
  const fleet = mockHub.fleetOf(host, RUNNER);
  const declining = async () => ((await fleet.get(`/api/fleet/runners/${runner.runnerId}`)).body.declining as { lever_kind: string }[]).map((entry) => entry.lever_kind);
  await host.stepHost();
  const first = (await mockHub.seed.chunk(pricedChunk({ review: false }))).body.chunk_id;
  const spent = await stepUntil(host, async () => (await runner.leases()).body.items.find((item) => item.chunk_id === first), (lease) => lease !== undefined, { stallPasses: PASSES });
  await stepUntil(host, async () => (await runner.leases()).body.items.find((item) => item.lease_id === spent!.lease_id)?.state, (state) => state === 'closed', { stallPasses: PASSES });
  const second = (await mockHub.seed.chunk(pricedChunk({ review: false }))).body.chunk_id;
  await stepUntil(host, declining, (levers) => levers.includes('budget'), { stallPasses: PASSES });
  expect((await runner.leases()).body.items.filter((item) => item.chunk_id === second)).toEqual([]);

  await host.reconfigure({ runner: [{ name: RUNNER, throttle: { budget: { usd: 100 } } }] });
  await stepUntil(host, async () => (await runner.leases()).body.items.some((item) => item.chunk_id === second), Boolean, { stallPasses: PASSES });
  await stepUntil(host, declining, (levers) => !levers.includes('budget'), { stallPasses: PASSES });
});

test('test_a_runner_spending_through_its_budget_trips_its_ceiling_and_stays_tripped', async ({ mockHub, runnerHosts, clock }) => {
  const host = await pricedHost(runnerHosts, true);
  const runner = host.runners[RUNNER]!;
  const leasesOf = async (node: string) => (await runner.leases()).body.items.filter((item) => item.node_name === node);

  await host.stepHost();
  expect((await host.api.subscriptions()).body.items.find((item) => item.slug === 'anthropic')).toBeDefined();

  await mockHub.seed.chunk(pricedChunk());
  // The ceiling is judged at the start of a pass, before that pass's worker has spent: the first lease is unpaused.
  await stepUntil(host, async () => (await leasesOf('build')).length, (count) => count > 0, { stallPasses: PASSES });
  expect((await runner.status()).body.pause.local).toBe(false);

  // The admitted step spends through the budget and on to the ceiling: the ceiling trips.
  const pause = await stepUntil(host, async () => (await runner.status()).body.pause, (state) => state.local, { stallPasses: PASSES });
  expect(pause.local_reason).toContain('spend ceiling');

  // The spend ages out of the window, which would admit the budget again; the ceiling stays tripped.
  await budgetAdmits(host, clock);
  await host.step();
  const status = (await runner.status()).body;
  expect(status.pause.local).toBe(true);
  expect(status.throttle?.state).toBe('braked');
  expect(await leasesOf('review')).toEqual([]);
  expect(await leasesOf('build')).toHaveLength(1);
});

test('a live budget edit agrees across host, hub and claim enforcement', async ({ mockHub, runnerHosts }) => {
  const host = await runnerHosts.create();
  const runner = host.runners[RUNNER]!;
  const fleet = mockHub.fleetOf(host, RUNNER);
  seedSyntheticSpend(host, runner.id, 7);
  for (const [budget, declined] of [[5, true], [10, false]] as const) {
    const edit = await host.cli(['settings', 'set', 'throttle.budget.usd', String(budget), '--runner', runner.id]);
    expect(edit.code, edit.stderr).toBe(0);
    await mockHub.captured.reset();
    expect((await host.step()).outcome).toBe('completed');
    const peeks = (await mockHub.captured.read()).body.requests.filter((request) => request.path === '/api/fleet/queue/peek');
    expect(peeks.length).toBeGreaterThan(0);
    for (const peek of peeks) {
      expect((peek.body as { shell_only?: boolean }).shell_only ?? false).toBe(declined);
    }
    const local = (await host.api.runners()).body.items.find((item) => item.runner_id === runner.id)!.throttle;
    const detail = (await runner.status()).body.throttle;
    expect(local).toEqual(detail);
    expect(local?.state).toBe(declined ? 'declining' : 'admitting');
    expect(local?.declining).toEqual(declined ? ['budget'] : []);
    expect(local?.levers.find((lever) => lever.name === 'budget')?.reading).toBe(`$7.00 of $${budget.toFixed(2)} over the trailing 24h`);
    const hub = (await fleet.get(`/api/fleet/runners/${runner.id}`)).body;
    expect((hub.declining as { lever_kind: string }[]).map((item) => item.lever_kind)).toEqual(declined ? ['budget'] : []);
  }
});
