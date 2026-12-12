import { expect, stepChunkUntil, stepUntil, stepUntilHeld, test } from '../../harness/fixtures';

test.use({ isolation: 'fresh-tenant', claimBarrierEnabled: true });
test.slow();

const clients = ['python', 'winter'] as const;

for (const client of clients) {
  test(`Fleet ${client} reports a refused session-end without recording or retrying it`, async ({ fleetCli, runnerHost }) => {
    const runnerId = runnerHost.runners['runner-local']!.id;
    const worker = { url: `${runnerHost.url}/runners/${runnerId}`, leaseId: 'lease_missing', token: 'invalid' };
    const hook = await fleetCli.observeSessionEnd(worker, (env) => fleetCli(client, 'runner', ['session-end'], env));
    expect(hook.result).toMatchObject({ code: 0, stdout: '', stderr: expect.stringContaining('skipping') });
    expect(hook.calls).toMatchObject([{ method: 'POST', path: `/runners/${runnerId}/api/leases/lease_missing/session-end`, status: 404 }]);
    expect(JSON.parse(hook.calls[0]!.body)).not.toMatchObject({ recorded: true });
  });

  test(`Fleet ${client} sees the enrolled runner and resumes it over its socket`, async ({ api, runnerHost, fleetCli, testHub, tenant }) => {
    const runner = runnerHost.runners['runner-local']!;
    const status = await fleetCli(client, 'hub', ['status', '--hub-url', testHub.coordinates.url, '--tenant', tenant.id, '--json']);
    expect(status.code, status.stderr).toBe(0);
    expect(JSON.parse(status.stdout)).toMatchObject({ runners: { runners: [{ runner_id: runner.id }] } });
    expect((await api.post(`/api/runners/${runner.id}/pause`, { data: { by: 'operator' } })).status).toBe(200);
    await stepUntil(runnerHost, async () => (await runner.status()).body.pause.hub, (paused) => paused);
    expect((await runner.setPaused(true)).body).toMatchObject({ local_paused: true, hub_paused: true });
    const depth = await runner.bufferDepth();
    for (let attempt = 0; attempt < 2; attempt++) {
      const result = await fleetCli(client, 'runner', ['start', '--dir', runnerHost.dir, '--by', 'fleet proof']);
      const program = client === 'python' ? 'blizzard' : 'winter';
      const note = `note: it stays paused at the hub — clear that with \`${program} hub runner resume ${runner.id}\``;
      expect(result).toEqual({ code: 0, stderr: '', stdout: `runner ${runner.name} is no longer locally paused\n${note}\n` });
      expect((await runner.status()).body.pause).toMatchObject({ local: false, hub: true, effective: true });
      expect(await runner.bufferDepth()).toBe(depth + 1);
    }
  });
}

for (const hub of clients) {
  for (const runner of clients) {
    test(`Fleet ${hub} hub and ${runner} runner resume an answered worker and publish its staged output`, async ({
      api, claimBarrier, fleetCli, forge, project, repository, runnerHost, tenant, testHub, workerCheckpoint,
    }) => {
      const graph = {
        name: 'default-delivery', entry: 'inspect', nodes: {
          inspect: {
            executor: 'runner', session: 'resume', prompt: workerCheckpoint.snippet('claimed'), produces: ['report'],
            judgement: { prompt: "verdict('pass', 'inspection complete')\n", choices: { pass: { description: 'done', to: 'done' } } },
            retries: { max: 1, exhausted: 'escalate' },
          },
        },
      };
      const created = await api.post('/api/graphs', { data: { definition_yaml: JSON.stringify(graph) } });
      expect(created.status, JSON.stringify(created.body)).toBe(201);
      const repo = await repository();
      const title = 'inspect the workspace';
      const issue = await forge.createIssue(`${repo.owner}/${repo.name}`, { title });
      async function accepted(command: ReturnType<typeof fleetCli>) {
        const result = await command;
        expect(result.code, result.stderr).toBe(0);
        return result.stdout;
      }
      const operator = (...args: string[]) => fleetCli(hub, 'hub', [...args, '--hub-url', testHub.coordinates.url, '--tenant', tenant.id]);
      const json = async (...args: string[]) => JSON.parse(await accepted(operator(...args, '--json')));
      expect(await json('project', 'get', project.slug)).toMatchObject({ project_id: project.id });
      const ingest = ['chunk', 'ingest', `${repo.tokenPrefix}:${issue.number}`, '--project', project.slug];
      const { chunk_id: id } = await json(...ingest);
      expect(id).toBeTruthy();
      expect(await operator(...ingest)).toMatchObject({ code: 1, stdout: '', stderr: expect.stringContaining(id) });
      const local = runnerHost.runners['runner-local']!;
      const runnerId = local.id;
      const leases = async () => (await local.leases()).body.items.filter((lease) => lease.chunk_id === id);
      const detail = () => json('chunk', 'get', id);
      const promote = ['chunk', 'promote', id];
      expect(await operator(...promote, '--after', id)).toMatchObject({
        code: 1, stdout: '', stderr: expect.stringContaining('must not equal chunk_id'),
      });
      expect((await runnerHost.step()).outcome).toBe('completed');
      expect(await detail()).toMatchObject({ status: 'not_ready', route: null });
      expect(await leases()).toEqual([]);
      expect(await runnerHost.mockSessions()).toEqual([]);
      expect(await json(...promote)).toMatchObject({ chunk_id: id, status: 'ready' });
      // Pause after selection but before the real hub accepts the claim.
      const barrier = claimBarrier!;
      barrier.arm(id);
      let arrived = false;
      const arrival = barrier.arrived().then(() => { arrived = true; });
      const drive = (async () => {
        for (let i = 0; i < 30 && !arrived; i++) expect((await runnerHost.step()).outcome).toBe('completed');
      })();
      try {
        await Promise.race([arrival, drive]);
        expect(arrived, 'runner did not attempt the chunk claim').toBe(true);
        await accepted(operator('chunk', 'pause', id));
      } finally {
        barrier.release();
        await drive;
      }
      expect(await barrier.response()).toMatchObject({
        status: 409, body: { type: 'urn:blizzard:problem:claim-not-ready', status: 409, chunk_status: 'paused', instance: '/api/fleet/routes' },
      });
      expect(await detail()).toMatchObject({ status: 'paused', route: null });
      expect(await leases()).toEqual([]);
      expect(await runnerHost.mockSessions()).toEqual([]);
      await accepted(operator('chunk', 'resume', id));
      const identity = (leaseId: string) => ({
        url: `${runnerHost.url}/runners/${runnerId}`, leaseId, token: runnerHost.leaseToken(leaseId),
      });
      const prompt = 'Which branch should receive this change?';
      let questionId: string;
      let originalLeaseId: string;
      try {
        const lease = await stepUntilHeld(runnerHost, id, workerCheckpoint, 'claimed');
        originalLeaseId = lease.lease_id;
        expect(await detail()).toMatchObject({ chunk_id: id, status: 'running', route: { runner_id: runnerId } });
        const worker = identity(lease.lease_id);
        const run = (...args: string[]) => accepted(fleetCli(runner, 'runner', args, worker));
        expect(JSON.parse(await run('work-items', id))).toMatchObject({ items: [{ title }] });
        expect(JSON.parse(await run('chunk', 'notes'))).toEqual([]);
        const ask = ['ask', prompt, '--options', 'main|release'];
        const depth = await local.bufferDepth();
        expect(await fleetCli(runner, 'runner', ask, { ...worker, token: 'invalid' })).toMatchObject({
          code: 1, stdout: '', stderr: expect.stringContaining('does not authorize lease'),
        });
        expect((await local.asks()).body.items).toEqual([]);
        expect(await local.bufferDepth()).toBe(depth);
        expect(await leases()).toMatchObject([{ lease_id: lease.lease_id, state: 'running' }]);
        expect(await detail()).toMatchObject({ status: 'running', questions: [] });
        questionId = (await run(...ask)).trim();
        expect(questionId).toBeTruthy();
        expect((await local.asks()).body.items).toMatchObject([{ question_id: questionId }]);
      } finally {
        workerCheckpoint.release('claimed');
      }
      await stepChunkUntil(runnerHost, api, id, (status) => status === 'waiting_on_human');
      const question = { chunk_id: id, question_id: questionId, question: prompt, options: ['main', 'release'], answered: false };
      const parked = await detail();
      expect(parked).toMatchObject({ chunk_id: id, status: 'waiting_on_human', questions: [question] });
      // Address the real question from outside its tenant, then give the runner a pickup turn.
      const otherTenant = testHub.coordinates.commonTenantId!;
      expect(otherTenant).not.toBe(tenant.id);
      expect(await fleetCli(hub, 'hub', [
        'question', 'answer', questionId, 'release', '--hub-url', testHub.coordinates.url, '--tenant', otherTenant,
      ])).toMatchObject({ code: 1, stdout: '', stderr: expect.stringContaining(`unknown question ${questionId}`) });
      expect((await runnerHost.step()).outcome).toBe('completed');
      expect(await detail()).toMatchObject({ status: 'waiting_on_human', questions: [{ ...question, delivered: false }] });
      expect(await json('question', 'list', '--project', project.slug)).toMatchObject([question]);
      expect(await leases()).toMatchObject([{ lease_id: originalLeaseId }]);
      expect((await runnerHost.mockSessions()).find((item) => item.session_id === parked.questions[0].session_id)?.resumes).toEqual([]);
      // The mock executes the answer's tagged program on resume, keeping its prose as the human reply.
      const answer = `main\n<behavior-script>\n${workerCheckpoint.snippet('resumed')}</behavior-script>`;
      await accepted(operator('question', 'answer', questionId, answer));
      expect(await operator('question', 'answer', questionId, 'release')).toMatchObject({
        code: 1, stdout: '', stderr: expect.stringContaining('already answered'),
      });

      const input = `${runner} worker → ${hub} hub: ${id}`;
      try {
        const lease = await stepUntilHeld(runnerHost, id, workerCheckpoint, 'resumed');
        const worker = identity(lease.lease_id);
        const session = (await runnerHost.mockSessions()).find((item) => item.session_id === parked.questions[0].session_id);
        expect(session?.resumes).toContainEqual(expect.stringMatching(/\bmain$/));
        const run = (...args: string[]) => accepted(fleetCli(runner, 'runner', args, worker));
        expect(JSON.parse(await run('chunk', 'asks'))).toMatchObject([{ question_id: questionId, answered: true, answer }]);
        const create = ['artifact', 'create', '--name', 'report'];
        expect(await fleetCli(runner, 'runner', create, { ...worker, token: 'invalid', input })).toMatchObject({ code: 1, stdout: '' });
        expect(JSON.parse(await run('artifact', 'staged', '--content'))).toEqual([]);
        await accepted(fleetCli(runner, 'runner', create, { ...worker, input }));
        expect(JSON.parse(await run('artifact', 'staged', '--content'))).toMatchObject([{ name: 'report', content: input }]);
        // Session-end resolves a lease by runner scope, without authenticating a worker token.
        const end = (url: string) => fleetCli.observeSessionEnd({ ...worker, url }, (env) => fleetCli(runner, 'runner', ['session-end'], env));
        const count = () => fleetCli.sessionEndCount(runnerHost.dir, lease.lease_id);
        // The first worker turn already ended on this same lease when it asked.
        const before = count();
        const refused = await end(`${runnerHost.url}/runners/runner_missing`);
        expect(refused.result).toMatchObject({ code: 0, stdout: '', stderr: expect.stringContaining('skipping') });
        expect(refused.calls).toMatchObject([{
          method: 'POST', path: `/runners/runner_missing/api/leases/${lease.lease_id}/session-end`, status: 404,
        }]);
        expect(count()).toBe(before);
        expect(await leases()).toContainEqual(expect.objectContaining({ lease_id: lease.lease_id, state: 'running' }));
        expect(await detail()).toMatchObject({ status: 'running', route: { runner_id: runnerId } });
        expect(JSON.parse(await run('artifact', 'staged', '--content'))).toMatchObject([{ name: 'report', content: input }]);
        const hook = await end(worker.url);
        expect(hook.result).toEqual({ code: 0, stdout: '', stderr: '' });
        expect(hook.calls).toMatchObject([{ method: 'POST', path: `/runners/${runnerId}/api/leases/${lease.lease_id}/session-end`, status: 200 }]);
        expect(JSON.parse(hook.calls[0]!.body)).toMatchObject({ recorded: true, lease_id: lease.lease_id });
        expect(count()).toBe(before + 1);
      } finally {
        workerCheckpoint.release('resumed');
      }
      await stepChunkUntil(runnerHost, api, id, (status) => status === 'done');
      expect(await detail()).toMatchObject({
        chunk_id: id, status: 'done',
        history: expect.arrayContaining([expect.objectContaining({ from_node_name: 'inspect', choice_name: 'pass', to_node_id: 'done' })]),
        questions: [{ question_id: questionId, answered: true, delivered: true, answer }],
        artifacts: expect.arrayContaining([expect.objectContaining({ kind: 'asset', name: 'report', content: input })]),
      });
    });
  }
}
