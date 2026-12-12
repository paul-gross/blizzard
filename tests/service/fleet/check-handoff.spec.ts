import { expect, stepChunkUntil, stepUntilHeld, test, type Wire } from '../../harness/fixtures';
import { agent, define, mint, shell } from './shell-checks';

test.use({ isolation: 'fresh-tenant' });

for (const migration of ['authored', 'forced', 'auto', 'follow-latest'] as const) {
  test(`${migration} migration into shell holds the dirty source route for an operator`, async ({
    api, issue, project, repository, runnerHosts, workerCheckpoint,
  }) => {
    const repo = await repository();
    const host = await runnerHosts.create({ runnerRepositories: { [repo.name]: repo.origin! } });
    workerCheckpoint.release('verification');
    await define(api, `/api/projects/${project.slug}`, 'lint', `python3 - <<'PY'\n${workerCheckpoint.snippet('verification')}PY`);
    const targetName = migration === 'follow-latest' ? 'default-delivery' : 'new-delivery';
    const destination = () => mint(api, 'verify', { verify: shell(['lint']) }, targetName);
    if (migration === 'authored') await destination();
    const prompt = `import os, pathlib
root = pathlib.Path(os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')[0])
(root / '${repo.name}' / 'LANDED.md').write_text('uncommitted')
${workerCheckpoint.snippet('dirty')}
`;
    const source = await mint(api, 'build', migration === 'authored'
      ? { build: agent(prompt, `graph:${targetName}`) }
      : { build: agent(prompt, 'verify'), verify: agent('pass\n', 'done') });
    const { chunk } = await issue(`${migration} refusal`, { repository: repo });
    const id = chunk.chunk_id;
    const path = `/api/chunks/${id}`;
    expect((await api.post(`${path}/promote`)).status).toBe(202);
    const lease = await stepUntilHeld(host, id, workerCheckpoint, 'dirty');
    const before = (await api.get<Wire.ChunkDetail>(path)).body;
    expect(before.route).toMatchObject({ runner_id: host.runners['runner-local']!.id, environment_ids: [lease.environment_id] });
    expect(host.workspaceLayout(id, repo.name).landed).toBe(true);
    let intent: Wire.IntendedMigrationView | null = null;
    if (migration === 'follow-latest') {
      expect((await api.patch(`/api/graphs/${source}`, { data: { follow_latest: true } })).status).toBe(200);
      expect(await destination()).not.toBe(source);
    } else if (migration !== 'authored') {
      const graph = await destination();
      const change = await api.patch(path, { data: {
        intended_migration: { to_graph: graph, ...(migration === 'forced' ? { node: 'verify' } : {}) },
      } });
      expect(change.status, JSON.stringify(change.body)).toBe(202);
      intent = change.body.intended_migration;
      expect(intent).toMatchObject({ mode: migration, graph_id: graph });
    }
    workerCheckpoint.release('dirty');
    await stepChunkUntil(host, api, id, (status) => status === 'needs_human' || status === 'done');
    const after = (await api.get<Wire.ChunkDetail>(path)).body;
    expect(after).toMatchObject({
      status: 'needs_human', current_node_name: 'build', graph_id: source, latest_epoch: lease.epoch,
      escalation: { epoch: lease.epoch, cause: 'shell-handoff-refused' },
      migrations: [], history: [], artifacts: [], intended_migration: intent,
    });
    expect(after.route).toEqual(before.route);
    expect(after.escalation?.detail).toContain(targetName);
    expect(after.escalation?.detail).toContain('verify');
    const held = (await host.api.environments()).body.workspaces.flatMap((workspace) => workspace.items)
      .filter((environment) => environment.chunk_id === id);
    expect(held).toMatchObject([{ held: true, environment_id: lease.environment_id, runner_id: before.route!.runner_id }]);
    expect(host.workspaceLayout(id, repo.name).landed).toBe(true);
    expect(await host.originFile(repo.name, 'main', 'LANDED.md')).toBeUndefined();
    expect(workerCheckpoint.arrivals('verification')).toBe(0);
    expect((await host.runners['runner-local']!.leasesForChunk(id)).body.items).toMatchObject([
      { lease_id: lease.lease_id, node_name: 'build' },
    ]);
  });
}
