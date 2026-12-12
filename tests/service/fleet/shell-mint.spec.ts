import { expect, RUNNER_VERSION, stepChunkUntil, test, type Wire } from '../../harness/fixtures';
import { mint, reports, shell } from './shell-checks';

test.use({ isolation: 'fresh-tenant' });

test('shell authoring needs no runner; registration and claim must both opt in', async ({ api, issue, fleet, runnerHosts }) => {
  const graph = await mint(api, 'verify', { verify: shell([]) });
  const inspected = await api.get<Wire.GraphView>(`/api/graphs/${graph}`);
  expect(inspected.body.nodes).toMatchObject([{
    name: 'verify', executor: 'runner', mode: 'shell', checks: [], prompt: null, judgement_prompt: null,
    produces: [{ name: 'check-report', kind: 'asset' }],
  }]);
  const { chunk } = await issue('empty selection without a model');
  const id = chunk.chunk_id;
  expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);

  const legacy = await fleet('legacy');
  const capabilities = [{ harness_id: 'claude', default: true }];
  for (const optedIn of [false, true]) {
    const registration = { version: RUNNER_VERSION, workspace_id: 'w1', capabilities, ...(optedIn ? { shell_checks: true } : {}) };
    expect((await legacy.post('/api/fleet/runners', { data: registration })).status).toBe(201);
    const request = optedIn ? {} : { shell_checks: true };
    const peek = await legacy.post('/api/fleet/queue/peek', { data: { capabilities, ...request } });
    expect(peek.body.entries).toEqual([]);
    const claim = await legacy.post('/api/fleet/routes', {
      data: { chunk_id: id, workspace_id: 'w1', environment_ids: ['e1'], ...request },
    });
    expect(claim.status).toBe(409);
    expect(claim.body).toMatchObject({ type: 'urn:blizzard:problem:claim-incompatible', reason: 'capability' });
    expect((await api.get(`/api/chunks/${id}`)).body.route).toBeNull();
  }

  const host = await runnerHosts.create({ runnerSubscribed: false });
  await stepChunkUntil(host, api, id, (status) => status === 'done');
  const detail = (await api.get<Wire.ChunkDetail>(`/api/chunks/${id}`)).body;
  expect(detail.history).toMatchObject([{ from_node_name: 'verify', choice_name: 'pass' }]);
  expect(reports(detail)).toEqual([{ epoch: expect.any(Number), report: { version: 1, outcome: 'pass', summary: 'No checks run', results: [] } }]);
  expect((await host.runners['runner-local']!.leasesForChunk(id)).body.items).toMatchObject([{ node_name: 'verify', session_id: null }]);
  expect(await host.mockSessions()).toEqual([]);
});
