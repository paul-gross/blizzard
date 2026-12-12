import { expect, test } from '../../../harness/fixtures';
import { define } from '../shell-checks';

test.use({ isolation: 'fresh-tenant' });

test('Setup permissions apply to every owner; inherited rows remain separate from local edits', async ({
  api, repository, project, people, runnerHost, bearer,
}) => {
  const repo = await repository();
  const base = `/api/repositories/${repo.name}`;
  const workspace = `/api/projects/${project.slug}`;
  const link = `${workspace}/repository-links/${repo.name}`;
  const guest = (await people.create({ role: 'guest' })).api;
  const runner = await bearer(runnerHost.hubTokens().runners['runner-local']!);
  const command = `  printf '%s' "a b"  `;
  await define(api, base, 'lint', command, 'changed');
  const inherited = { slug: 'lint', command, policy: 'changed', source: 'repository', overrides: false };
  expect((await guest.get(`${link}/checks`)).body).toEqual({ revision: 0, local: [], effective: [inherited] });
  const data = { slug: 'lint', command: 'echo override' };
  const created = await api.post(`${link}/checks`, { headers: { 'If-Match': '0' }, data });
  expect(created.status).toBe(201);
  expect(created.body.effective).toEqual([{ ...data, policy: 'always', source: 'link', overrides: true }]);
  await define(api, workspace, 'lint', 'echo workspace');
  for (const owner of [base, link, workspace]) {
    const path = `${owner}/checks`;
    const visible = await guest.get(path);
    expect(visible.status).toBe(200);
    expect(visible.body.revision).toBe(1);
    expect((await runner.get(path)).status).toBe(403);
    const headers = { 'If-Match': '1' };
    for (const client of [guest, runner]) {
      expect((await client.post(path, { headers, data: { ...data, slug: 'other' } })).status).toBe(403);
      expect((await client.put(`${path}/lint`, { headers, data })).status).toBe(403);
      expect((await client.delete(`${path}/lint`, { headers })).status).toBe(403);
    }
    expect((await api.get(path)).body).toEqual(visible.body);
  }
  const path = `${link}/checks/lint`;
  const edit = { headers: { 'If-Match': '1' }, data: { ...data, command: 'echo edited' } };
  expect((await api.put(path, edit)).body.revision).toBe(2);
  const stale = await api.delete(path, { headers: edit.headers });
  expect(stale.status).toBe(409);
  expect(stale.body).toMatchObject({ type: 'urn:blizzard:problem:stale-checks', revision: 2, instance: path });
  expect((await api.delete(path, { headers: { 'If-Match': '2' } })).body).toEqual({ revision: 3, local: [], effective: [inherited] });
});
