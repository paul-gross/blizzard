import {
  chunkProgress, expect, FIXTURE_FORGE, stepChunkUntil, stepUntil, test, type ForgeApi, type HubApi, type Repository, type RunnerHosts, type Wire,
} from '../../harness/fixtures';
import { agent, define, mint, reports, shell } from './shell-checks';

test.use({ isolation: 'fresh-tenant' });

// Git sees the configured forge origin; the local SSH transport serves only this test's bare repositories.
async function checkHost(api: HubApi, forge: ForgeApi, hosts: RunnerHosts, repos: Repository[]) {
  const web = 'https://checks.invalid';
  const configured = await api.post('/api/config/apply', { data: {
    version: 3, forges: [{ slug: FIXTURE_FORGE, kind: 'github', api_base: forge.url, web_base: web }],
  } });
  expect(configured.ok, JSON.stringify(configured.body)).toBe(true);
  const remotes = repos.map((repo) => ({ name: repo.name, url: `git@checks.invalid:${repo.owner}/${repo.name}.git` }));
  const origins = Object.fromEntries(repos.map((repo) => [`${repo.owner}/${repo.name}.git`, repo.origin]));
  return hosts.create({
    runnerConfig: {
      tools: { path_prepend: ['${stubs}'] },
      workspace: [{ id: 'workspace-local', root: '${workspace}', provider: 'basic', base_branch: 'main', repo: remotes }],
    },
    runnerStubs: { ssh: `#!/usr/bin/env python3
import os, shlex, sys
origins = ${JSON.stringify(origins)}
command, path = shlex.split(sys.argv[-1])
assert sys.argv[-2] == 'git@checks.invalid' and command == 'git-upload-pack'
os.execlp('git', 'git', 'upload-pack', origins[path])
` },
  });
}

const readReport = `import json, subprocess
report = json.loads(subprocess.check_output(['blizzard', 'runner', 'artifact', 'get', 'check-report', '--node', 'verify', '--content']))
`;

test('a dirty two-repository build repairs the failed override from its report and passes on the same route', async ({
  api, forge, issue, project, repository, runnerHosts, workerCheckpoint,
}) => {
  test.slow();
  const first = await repository();
  const second = await repository();
  const [a, b] = first.name < second.name ? [first, second] : [second, first];
  const host = await checkHost(api, forge, runnerHosts, [a, b]);
  const workspace = `/api/projects/${project.slug}`;
  workerCheckpoint.release('lint');
  await define(api, workspace, 'lint', `python3 - <<'PY' || exit 1
${workerCheckpoint.snippet('lint')}PY
test -f ${a.name}/draft && test -f ${b.name}/draft && echo workspace`);
  await define(api, `/api/repositories/${a.name}`, 'test', 'cat draft', 'changed');
  await define(api, `/api/repositories/${b.name}`, 'test', 'exit 99');
  await define(api, `${workspace}/repository-links/${b.name}`, 'test',
    'cat draft; echo override >&2; grep -qx repaired draft', 'changed');
  const build = `import os, pathlib
root = pathlib.Path(os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')[0])
(root / '${a.name}' / 'draft').write_text('ready\\n')
(root / '${b.name}' / 'draft').write_text('broken\\n')
`;
  const repair = readReport + `import os, pathlib
failed, = [row for row in report['results'] if not row['passed']]
assert report['outcome'] == 'fail' and failed['stderr']['text'] == 'override\\n'
root = pathlib.Path(os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')[0])
draft = root / failed['repository_slug'] / 'draft'
assert draft.read_text() == failed['stdout']['text'] == 'broken\\n'
draft.write_text('repaired\\n')
`;
  workerCheckpoint.release('reviewed');
  const review = readReport + `assert report['outcome'] == 'pass'
assert report['results'][-1]['stdout']['text'] == 'repaired\\n'
${workerCheckpoint.snippet('reviewed')}`;
  await mint(api, 'build', {
    build: agent(build, 'verify'),
    verify: shell(['lint', 'test'], 'review', 'repair'),
    repair: agent(repair, 'verify'),
    review: agent(review, 'done'),
  });
  const { chunk } = await issue('repair from evidence', { repository: a });
  const id = chunk.chunk_id;
  expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);
  const detail = await stepUntil(host, async () => (await api.get<Wire.ChunkDetail>(`/api/chunks/${id}`)).body,
    (state) => state.status === 'done' || state.status === 'needs_human' || state.history.length > 5, { progress: chunkProgress });
  expect(detail.status, JSON.stringify(detail.escalation)).toBe('done');
  expect(detail.history.map((step) => [step.from_node_name, step.choice_name])).toEqual([
    ['build', 'pass'], ['verify', 'fail'], ['repair', 'pass'], ['verify', 'pass'], ['review', 'pass'],
  ]);
  const versions = reports(detail);
  const leases = (await host.runners['runner-local']!.leasesForChunk(id)).body.items;
  expect(leases.map((lease) => lease.node_name)).toEqual(['build', 'verify', 'repair', 'verify', 'review']);
  expect((await host.mockSessions()).flatMap((session) => session.invocations)).toHaveLength(6);
  const visits = leases.filter((lease) => lease.node_name === 'verify');
  expect(workerCheckpoint.arrivals('lint')).toBe(visits.length);
  expect(workerCheckpoint.arrivals('reviewed')).toBe(1);
  expect(versions.map((version) => version.epoch)).toEqual(visits.map((lease) => lease.epoch));
  expect(versions[0]!.epoch).toBeLessThan(versions[1]!.epoch);
  for (const [index, visit] of visits.entries()) {
    expect(visit).toMatchObject({ harness_id: null, resolved_model: null, session_id: null });
    const passed = index === 1;
    expect(versions[index]!.report).toMatchObject({
      version: 1, outcome: passed ? 'pass' : 'fail', summary: passed ? '3/3 checks passed' : '2/3 checks passed',
      results: [
        { repository_id: null, slug: 'lint', passed: true, stdout: { text: 'workspace\n' } },
        { repository_slug: a.name, slug: 'test', passed: true, stdout: { text: 'ready\n' } },
        { repository_slug: b.name, slug: 'test', passed, exit_code: passed ? 0 : 1, timed_out: false,
          stdout: { text: passed ? 'repaired\n' : 'broken\n', truncated: false }, stderr: { text: 'override\n', truncated: false } },
      ],
    });
  }
});

for (const scenario of ['failed prerequisite', 'no definitions', 'clean changed-only'] as const) {
  test(`${scenario} routes directly from the shell visit`, async ({ api, forge, issue, project, repository, runnerHosts }) => {
    const repo = await repository();
    const host = await checkHost(api, forge, runnerHosts, [repo]);
    const red = scenario === 'failed prerequisite';
    if (red) await define(api, `/api/projects/${project.slug}`, 'preflight', 'echo blocked >&2; exit 7');
    if (scenario === 'clean changed-only') await define(api, `/api/repositories/${repo.name}`, 'preflight', 'exit 9', 'changed');
    await mint(api, 'verify', {
      verify: shell(['preflight'], 'build', 'done'),
      build: agent('pass\n', 'done'),
    });
    const { chunk } = await issue(scenario, { repository: repo });
    const id = chunk.chunk_id;
    expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);
    await stepChunkUntil(host, api, id, (status) => status === 'done');
    const detail = (await api.get<Wire.ChunkDetail>(`/api/chunks/${id}`)).body;
    const versions = reports(detail);
    expect(versions).toHaveLength(1);
    expect(detail.history[0]).toMatchObject({ from_node_name: 'verify', choice_name: red ? 'fail' : 'pass' });
    const leases = (await host.runners['runner-local']!.leasesForChunk(id)).body.items;
    expect(leases.map((lease) => lease.node_name)).toEqual(red ? ['verify'] : ['verify', 'build']);
    if (red) {
      expect(await host.mockSessions()).toEqual([]);
      expect(versions[0]!.report).toMatchObject({ outcome: 'fail', results: [{ exit_code: 7, stderr: { text: 'blocked\n' } }] });
    } else {
      expect(versions[0]!.report).toEqual({ version: 1, outcome: 'pass', summary: 'No checks run', results: [] });
    }
  });
}
