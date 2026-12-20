import { expect, runnerTest as test, stepUntil } from '../../harness/fixtures';

test('an untyped identity failure is retried, then a typed refusal halts until credential rotation', async ({ mockHub, runnerHosts }) => {
  const host = await runnerHosts.create({ runnerStarted: false });
  const runner = host.runners['runner-local']!;
  await mockHub.seed.revokeRunnerToken(runner.id);
  await mockHub.levers.arm('legacy_identity_refusals', { remaining: 1 });

  await host.restart();
  await host.step();
  expect(host.log().split('\n').some((line) => line.includes('"operation": "GET /api/fleet/identity"') && line.includes('"status": 401') && line.includes('"event": "hub call failed"'))).toBe(true);
  expect((await runner.status()).body.identity?.state).not.toBe('refused');
  expect((await mockHub.levers.list()).body.active.some((lever) => lever.kind === 'legacy_identity_refusals')).toBe(false);
  await host.step();
  expect((await runner.status()).body.identity?.state).toBe('refused');
  expect((await host.api.runners()).body.items.find((item) => item.runner_id === runner.id)).toMatchObject({ state: 'halted', served: true });

  const chunkId = (await mockHub.seed.chunk({ entry: 'build', nodes: {
    build: { executor: 'runner', prompt: "print('worked')\n", judged_by: 'worker', judgement_prompt: "verdict('pass', 'done')\n", choices: [{ name: 'pass', to: 'done' }] },
  } })).body.chunk_id;
  await host.step();
  expect((await runner.leases()).body.items.filter((lease) => lease.chunk_id === chunkId)).toEqual([]);

  const token = (await mockHub.enroll.rotate(runner.id)).body.token;
  await host.stop();
  const set = await host.shell(`winter-fleet runner token set --runner runner-local --dir '${host.dir}'`, `${token}\n`);
  expect(set.code, set.stdout + set.stderr).toBe(0);
  await host.restart();
  const reader = (await mockHub.enroll.runner({ name: 'reader' })).body.token;
  await stepUntil(host, async () => (await mockHub.fleet(reader).get(`/api/fleet/chunks/${chunkId}`)).body.status as string, (status) => status === 'done');
  expect((await runner.leases()).body.items.filter((lease) => lease.chunk_id === chunkId)).toMatchObject([{ state: 'closed' }]);
});
