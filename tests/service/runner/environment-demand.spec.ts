import { expect, holdingChunk, runnerTest as test, stepUntil } from '../../harness/fixtures';

test('a real runner reaches past oversized demand on the mock hub', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const large = { ...holdingChunk(workerCheckpoint), chunk_id: 'ch_large_demand', environments_wanted: 2 };
  const small = { ...holdingChunk(workerCheckpoint), chunk_id: 'ch_small_demand' };
  expect((await mockHub.seed.chunk(large)).status).toBe(201);
  expect((await mockHub.seed.chunk(small)).status).toBe(201);
  const runner = runnerHost.runners['runner-local']!;
  await stepUntil(runnerHost, async () => (await runner.leases()).body.items, (leases) => leases.some((lease) => lease.chunk_id === small.chunk_id));
  const requests = (await mockHub.captured.read()).body.requests.filter((request) => request.path === '/api/fleet/routes');
  expect(requests.some((request) => (request.body as { chunk_id: string }).chunk_id === large.chunk_id)).toBe(false);
  expect(requests.some((request) => (request.body as { chunk_id: string }).chunk_id === small.chunk_id)).toBe(true);
});

test('the mock hub fences incomplete-binding recovery on a real runner route', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const chunk = { ...holdingChunk(workerCheckpoint), chunk_id: 'ch_incomplete_binding' };
  expect((await mockHub.seed.chunk(chunk)).status).toBe(201);
  const runner = runnerHost.runners['runner-local']!;
  await stepUntil(runnerHost, async () => (await runner.leases()).body.items, (leases) => leases.some((lease) => lease.chunk_id === chunk.chunk_id));
  const fleet = mockHub.fleetOf(runnerHost, 'runner-local');
  const statuses = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  const status = (statuses.body as unknown as { route_id: string; route_workspace_id: string; route_environment_ids: string[]; latest_epoch: number }[])[0]!;
  const rekeyPath = `/api/fleet/chunks/${chunk.chunk_id}/route-token/recovery`;
  const token = await fleet.post(rekeyPath, { params: { route_id: status.route_id } });
  expect(token.status).toBe(200);
  const staleRekey = await fleet.post(rekeyPath, { params: { route_id: 'stale' } });
  expect(staleRekey.status).toBe(403);
  const path = `/api/fleet/chunks/${chunk.chunk_id}/release-incomplete-binding`;
  const body = { epoch: status.latest_epoch ?? 0, route_token: token.body.route_token, route_id: status.route_id,
    workspace_id: status.route_workspace_id, environment_ids: status.route_environment_ids,
    local_environment_ids: [], local_workspace_ids: [] };
  const stale = await fleet.post(path, { data: { ...body, route_id: 'stale' } });
  expect(stale.status, JSON.stringify(stale.body)).toBe(409);
  const active = { kind: 'active-dormant', epoch: status.latest_epoch ?? 0, route_id: status.route_id,
    workspace_id: status.route_workspace_id, environment_ids: status.route_environment_ids };
  expect((await fleet.post(path, { data: { ...active, route_id: 'stale' } })).status).toBe(409);
  expect((await fleet.post(path, { data: active })).status).toBe(200);
  const after = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  expect((after.body as unknown as { route_id: string | null }[])[0]!.route_id).toBeNull();
});

test('the mock hub fences throttled release on a real runner route', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const chunk = { ...holdingChunk(workerCheckpoint), chunk_id: 'ch_throttle_release' };
  expect((await mockHub.seed.chunk(chunk)).status).toBe(201);
  const runner = runnerHost.runners['runner-local']!;
  await stepUntil(runnerHost, async () => (await runner.leases()).body.items, (leases) => leases.some((lease) => lease.chunk_id === chunk.chunk_id));
  const fleet = mockHub.fleetOf(runnerHost, 'runner-local');
  const statuses = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  const route = (statuses.body as unknown as { route_id: string; latest_epoch: number }[])[0]!;
  const token = await fleet.post(`/api/fleet/chunks/${chunk.chunk_id}/route-token`);
  expect(token.status).toBe(200);
  const path = `/api/fleet/chunks/${chunk.chunk_id}/release-throttled`;
  const body = { epoch: route.latest_epoch ?? 0, route_id: route.route_id, route_token: token.body.route_token };
  expect((await fleet.post(path, { data: { ...body, route_id: 'stale' } })).status).toBe(409);
  expect((await fleet.post(path, { data: { ...body, route_token: 'wrong' } })).status).toBe(403);
  expect((await fleet.post(path, { data: body })).status).toBe(200);
  const after = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  expect((after.body as unknown as { route_id: string | null }[])[0]!.route_id).toBeNull();
});

test('the mock hub refuses legacy recovery while a current decision is open', async ({ mockHub, runnerHost, workerCheckpoint }) => {
  const chunk = { ...holdingChunk(workerCheckpoint), chunk_id: 'ch_decision_recovery', current_visit_open_decision: true };
  expect((await mockHub.seed.chunk(chunk)).status).toBe(201);
  const runner = runnerHost.runners['runner-local']!;
  await stepUntil(runnerHost, async () => (await runner.leases()).body.items, (leases) => leases.some((lease) => lease.chunk_id === chunk.chunk_id));
  const fleet = mockHub.fleetOf(runnerHost, 'runner-local');
  const statuses = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  const route = (statuses.body as unknown as { route_id: string; route_workspace_id: string; route_environment_ids: string[]; latest_epoch: number }[])[0]!;
  const token = await fleet.post(`/api/fleet/chunks/${chunk.chunk_id}/route-token`);
  expect(token.status).toBe(200);
  const refused = await fleet.post(`/api/fleet/chunks/${chunk.chunk_id}/release-incomplete-binding`, { data: {
    epoch: route.latest_epoch ?? 0, route_id: route.route_id, route_token: token.body.route_token,
    workspace_id: route.route_workspace_id, environment_ids: route.route_environment_ids,
    local_environment_ids: [], local_workspace_ids: [],
  } });
  expect(refused.status).toBe(409);
  expect(refused.body.reason).toBe('not-running');
  const after = await fleet.get('/api/fleet/chunk-statuses', { params: { chunk_id: chunk.chunk_id } });
  expect((after.body as unknown as { route_id: string }[])[0]!.route_id).toBe(route.route_id);
});
