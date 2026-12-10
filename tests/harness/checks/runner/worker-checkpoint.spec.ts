import { expect, leaseProgress, runnerTest as test, stepUntil, stepUntilHeld, type MockChunkSpec } from '../../fixtures';

const RUNNER = 'runner-local';

/** A one-node chunk whose worker runs `prompt` as its spawn turn and then passes. */
function checkpointed(prompt: string): MockChunkSpec {
  return {
    entry: 'build',
    nodes: {
      build: {
        executor: 'runner',
        session: 'resume',
        judged_by: 'worker',
        prompt,
        judgement_prompt: "verdict('pass', 'the mock harness finished; checks are green')\n",
        choices: [{ name: 'pass', description: 'done', to: 'done' }],
        retries_max: 1,
      },
    },
    work_refs: [{ source: 'mock', ref: 'toy-api/issues/1' }],
  };
}

test('a worker held at a checkpoint keeps its lease open until released, then completes', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const runner = runnerHost.runners[RUNNER]!;
  const environments = async () => (await runnerHost.api.environments()).body.workspaces.flatMap((workspace) => workspace.items);
  expect((await environments()).filter((environment) => environment.held)).toEqual([]);
  const chunkId = (await mockHub.seed.chunk(checkpointed(workerCheckpoint.snippet('gate')))).body.chunk_id;
  const lease = async () => (await runner.leases()).body.items.find((item) => item.chunk_id === chunkId);

  // Stepping reaches the checkpoint: the worker is there, and its lease is still open.
  let arrived = false;
  void workerCheckpoint.reached('gate').then(() => (arrived = true));
  await stepUntil(runnerHost, async () => arrived, (here) => here);
  await workerCheckpoint.reached('gate');
  expect((await lease())?.closed_at ?? null).toBeNull();
  const held = (await environments()).filter((environment) => environment.chunk_id === chunkId);
  expect(held).toHaveLength(1);
  expect(held[0]).toMatchObject({ held: true, chunk_id: chunkId, runner_id: runner.id });

  // Further passes leave it open: the worker is held, not slow.
  for (let pass = 0; pass < 3; pass++) expect((await runnerHost.step()).outcome).toBe('completed');
  expect((await lease())?.closed_at ?? null).toBeNull();

  workerCheckpoint.release('gate');
  const closed = await stepUntil(runnerHost, lease, (found) => found?.closed_at != null, { progress: leaseProgress });
  expect(closed?.state).toBe('closed');
  const released = await environments();
  expect(released.filter((environment) => environment.held || environment.chunk_id === chunkId)).toEqual([]);
});

test('a checkpoint released before the worker arrives lets it straight through', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  workerCheckpoint.release('early');
  const runner = runnerHost.runners[RUNNER]!;
  const chunkId = (await mockHub.seed.chunk(checkpointed(workerCheckpoint.snippet('early')))).body.chunk_id;
  await stepUntil(runnerHost, async () => (await runner.leases()).body.items.find((item) => item.chunk_id === chunkId), (found) => found?.closed_at != null, { progress: leaseProgress });
  await workerCheckpoint.reached('early');
});

test('a wait spends no stall budget while a worker is at work', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const runner = runnerHost.runners[RUNNER]!;
  const chunkId = (await mockHub.seed.chunk(checkpointed(workerCheckpoint.snippet('slow')))).body.chunk_id;
  await stepUntilHeld(runnerHost, chunkId, workerCheckpoint, 'slow');

  // The worker stays held, changing nothing, for several budgets' worth of passes.
  let reads = 0;
  const lease = async () => {
    if (++reads === 12) workerCheckpoint.release('slow');
    return (await runner.leases()).body.items.find((item) => item.chunk_id === chunkId);
  };
  await stepUntil(runnerHost, lease, (found) => found?.closed_at != null, { stallPasses: 4, progress: leaseProgress });
});

test('a wait fails once its budget of passes changes nothing with no worker at work', async ({ runnerHost }) => {
  await expect(stepUntil(runnerHost, async () => false, (reached) => reached, { stallPasses: 3 })).rejects.toThrow('no progress within 3 passes');
});

test('a wait with a worker held at work fails with its stall error before the test times out', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  test.setTimeout(15_000);
  const chunkId = (await mockHub.seed.chunk(checkpointed(workerCheckpoint.snippet('stuck')))).body.chunk_id;
  await stepUntilHeld(runnerHost, chunkId, workerCheckpoint, 'stuck');
  try {
    await expect(stepUntil(runnerHost, async () => false, (reached) => reached)).rejects.toThrow('a worker at work for the wait');
  } finally {
    workerCheckpoint.release('stuck');
  }
});
