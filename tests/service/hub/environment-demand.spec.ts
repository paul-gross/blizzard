import { expect, test } from '../../harness/fixtures';

test.use({ isolation: 'fresh-tenant' });

test('a mock runner skips demand beyond its limit and the hub refuses an invalid claim', async ({ api, issue, mockRunner }) => {
  const graph = { name: 'default-delivery', entry: 'build', nodes: { build: {
    executor: 'runner', prompt: '# build', judgement: { prompt: '# judge', choices: { pass: { description: 'done', to: 'done' } } },
    retries: { max: 1, exhausted: 'escalate' },
  } } };
  expect((await api.post('/api/graphs', { data: { definition_yaml: JSON.stringify(graph) } })).status).toBe(201);
  const big = (await issue('large demand')).chunk.chunk_id;
  const small = (await issue('single demand')).chunk.chunk_id;
  expect((await api.patch(`/api/chunks/${big}`, { data: { environments_wanted: 2 } })).status).toBe(202);
  expect((await api.post(`/api/chunks/${big}/promote`)).status).toBe(202);
  expect((await api.post(`/api/chunks/${small}/promote`)).status).toBe(202);
  const runner = await mockRunner('demand');
  expect((await runner.drive('register')).body.status).toBe(201);
  const refused = await runner.drive('claim', { chunk_id: big, environment_ids: ['e1'] });
  expect(refused.body.claimed).toBe(false);
  expect(refused.body.response).toMatchObject({ reason: 'environment' });
  const selected = await runner.drive('claim-next', { strict: true });
  expect(selected.body.claimed).toBe(true);
  expect((await api.get(`/api/chunks/${small}`)).body.status).toBe('running');
});

test('a mock runner recovers an incomplete binding through the real hub', async ({ api, issue, mockRunner }) => {
  const graph = { name: 'default-delivery', entry: 'build', nodes: { build: {
    executor: 'runner', prompt: '# build', judgement: { prompt: '# judge', choices: { pass: { description: 'done', to: 'done' } } },
    retries: { max: 1, exhausted: 'escalate' },
  } } };
  expect((await api.post('/api/graphs', { data: { definition_yaml: JSON.stringify(graph) } })).status).toBe(201);
  const id = (await issue('incomplete binding')).chunk.chunk_id;
  expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);
  const runner = await mockRunner('recovery');
  expect((await runner.drive('register')).body.status).toBe(201);
  const claim = (await runner.drive('claim', { chunk_id: id })).body;
  expect(claim.claimed).toBe(true);
  const observed = (await runner.drive('chunk-statuses', { chunk_ids: [id] })).body as unknown as {
    response: { body: { route_id: string; route_workspace_id: string; route_environment_ids: string[]; latest_epoch: number }[] };
  };
  const route = observed.response.body[0]!;
  const rekey = (await runner.drive('rekey-for-recovery', { chunk_id: id, route_id: route.route_id })).body as unknown as {
    status: number; response: { route_token: string };
  };
  expect(rekey.status).toBe(200);
  expect(rekey.response.route_token).not.toBe(claim.response!.route_token);
  const denied = (await runner.drive('rekey-for-recovery', { chunk_id: id, route_id: 'stale' })).body as { status: number };
  expect(denied.status).toBe(403);
  const body = { chunk_id: id, epoch: route.latest_epoch, route_token: rekey.response.route_token,
    route_id: route.route_id, workspace_id: route.route_workspace_id, environment_ids: route.route_environment_ids,
    local_environment_ids: [], local_workspace_ids: [] };
  const stale = (await runner.drive('release-incomplete-binding', { ...body, route_id: 'stale' })).body as { status: number };
  expect(stale.status).toBe(409);
  const released = (await runner.drive('release-incomplete-binding', body)).body as { status: number };
  expect(released.status).toBe(200);
  expect((await api.get(`/api/chunks/${id}`)).body.status).toBe('ready');
  const replacement = (await runner.drive('claim', { chunk_id: id })).body;
  expect(replacement.claimed).toBe(true);
  const current = (await runner.drive('chunk-statuses', { chunk_ids: [id] })).body as unknown as typeof observed;
  const next = current.response.body[0]!;
  expect(next.route_id).not.toBe(route.route_id);
  const staleRekey = (await runner.drive('rekey-for-recovery', { chunk_id: id, route_id: route.route_id })).body as { status: number };
  expect(staleRekey.status).toBe(403);
  const active = {
    kind: 'active-dormant', chunk_id: id, epoch: next.latest_epoch, route_id: next.route_id,
    workspace_id: next.route_workspace_id, environment_ids: next.route_environment_ids,
  };
  const staleActive = (await runner.drive('release-incomplete-binding', { ...active, route_id: route.route_id })).body as { status: number };
  expect(staleActive.status).toBe(409);
  const releaseReplacement = (await runner.drive('release-incomplete-binding', active)).body as { status: number };
  expect(releaseReplacement.status).toBe(200);
  const third = (await runner.drive('claim', { chunk_id: id })).body;
  expect(third.claimed).toBe(true);
  const latest = (await runner.drive('chunk-statuses', { chunk_ids: [id] })).body as unknown as typeof observed;
  const throttled = { chunk_id: id, epoch: latest.response.body[0]!.latest_epoch,
    route_id: latest.response.body[0]!.route_id, route_token: third.response!.route_token };
  const staleThrottle = (await runner.drive('release-throttled', { ...throttled, route_id: next.route_id })).body as { status: number };
  expect(staleThrottle.status).toBe(409);
  const releasedThrottle = (await runner.drive('release-throttled', throttled)).body as { status: number };
  expect(releasedThrottle.status).toBe(200);
});

test('a real hub refuses legacy recovery while a current decision is open', async ({ api, issue, mockRunner }) => {
  const graph = { name: 'default-delivery', entry: 'build', nodes: { build: {
    executor: 'runner', prompt: '# build', judgement: { prompt: '# judge', choices: { pass: { description: 'done', to: 'done' } } },
    retries: { max: 1, exhausted: 'escalate' },
  } } };
  expect((await api.post('/api/graphs', { data: { definition_yaml: JSON.stringify(graph) } })).status).toBe(201);
  const id = (await issue('decision recovery')).chunk.chunk_id;
  expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);
  const runner = await mockRunner('decision-recovery');
  expect((await runner.drive('register')).body.status).toBe(201);
  const claim = (await runner.drive('claim', { chunk_id: id })).body;
  expect(claim.claimed).toBe(true);
  const decision = (await runner.drive('decide', { chunk_id: id })).body as { status: number };
  expect(decision.status).toBe(200);
  const observed = (await runner.drive('chunk-statuses', { chunk_ids: [id] })).body as unknown as {
    response: { body: { route_id: string; route_workspace_id: string; route_environment_ids: string[]; latest_epoch: number }[] };
  };
  const route = observed.response.body[0]!;
  const refused = (await runner.drive('release-incomplete-binding', {
    chunk_id: id, epoch: route.latest_epoch, route_token: claim.response!.route_token,
    route_id: route.route_id, workspace_id: route.route_workspace_id, environment_ids: route.route_environment_ids,
    local_environment_ids: [], local_workspace_ids: [],
  })).body as { status: number; response: { reason: string } };
  expect(refused.status).toBe(409);
  expect(refused.response.reason).toBe('not-running');
});
