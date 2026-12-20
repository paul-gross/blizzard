import { chunkProgress, expect, stepUntil, test, type Wire } from '../harness/fixtures';

test.use({ isolation: 'fresh-tenant' });

/** Matches a dot-joined line's parts in order, whatever spacing and word joiners (U+2060) the join sets round its dots. */
const joined = (...parts: string[]): RegExp => new RegExp(parts.join('[\\s\\u2060]*·[\\s\\u2060]*'));

test('a shell retry keeps the failed and passing streams on their own visits', async ({
  api, issue, narrowViewport, page, project, repository, runnerHosts, wideViewport,
}) => {
  test.setTimeout(240_000);
  await page.setViewportSize(wideViewport);
  const repo = await repository();
  const host = await runnerHosts.create({ runnerRepositories: { [repo.name]: repo.origin! } });
  const command = [
    'if test -f .visited; then echo second-out; echo second-err >&2; exit 0; fi',
    "touch .visited; printf 'first-out%04096d\\n' 0; echo first-err >&2; exit 7",
  ].join('\n');
  const check = await api.post(`/api/projects/${project.slug}/checks`, {
    data: { slug: 'probe', command }, headers: { 'If-Match': '0' },
  });
  expect(check.status).toBe(201);
  const graph = { name: 'default-delivery', entry: 'verify', nodes: {
    verify: { executor: 'runner', mode: 'shell', checks: [{ slug: 'probe', timeout: 15 }], judgement: { choices: {
      pass: { description: 'Passed', to: 'done' }, fail: { description: 'Retry', to: 'verify' },
    } }, retries: { max: 2, exhausted: 'escalate' } },
  } };
  const minted = await api.post('/api/graphs', { data: { definition_yaml: JSON.stringify(graph) } });
  expect(minted.status).toBe(201);
  await page.goto(`/graphs/${minted.body.graph_id}`);
  const node = page.getByTestId('graph-detail-node-row');
  await expect(node).toContainText('shell: probe');
  const card = page.getByTestId('graph-diagram-node');
  await expect(card).toContainText('shell: probe');
  await card.click();
  await expect(page.getByTestId('graph-diagram-detail-node')).toContainText('shell: probe');
  await expect(node).toContainText('fail → verify');
  await expect(node).toContainText('pass → done');

  const id = (await issue('Inspect check visits', { repository: repo })).chunk.chunk_id;
  expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);
  const detail = await stepUntil(host, async () => (await api.get<Wire.ChunkDetail>(`/api/chunks/${id}`)).body,
    (row) => ['done', 'needs_human', 'stopped'].includes(row.status), { stallPasses: 80, progress: chunkProgress });
  expect(detail.status).toBe('done');
  const reports = detail.artifacts.filter((asset) => asset.name === 'check-report').sort((a, b) => a.epoch - b.epoch);
  expect(reports).toHaveLength(2);
  const viewer = page.getByTestId('artifacts-tab-artifact');
  for (const viewport of [wideViewport, narrowViewport]) {
    await page.setViewportSize(viewport);
    await page.goto(`/board/chunk/${id}?tab=artifacts`);
    for (const [index, visit] of ['first', 'second'].entries()) {
      const report = reports[index]!;
      const item = page.locator(`[data-testid="artifacts-tab-nav-item"][data-artifact-key="${report.key}"]`);
      await item.click();
      await expect(viewer).toContainText(joined('verify', `visit ${report.epoch}`, index ? 'pass' : 'fail'));
      await expect(viewer).toContainText(joined('Workspace / probe', ...(index ? ['pass', 'exit 0'] : ['fail', 'exit 7'])));
      for (const stream of ['out', 'err']) {
        const details = viewer.locator('details').filter({ hasText: `std${stream}` });
        const output = details.locator('pre');
        if (viewport === narrowViewport) await expect(output).toBeHidden();
        await details.locator('summary').click();
        await expect(output).toBeVisible();
        const suffix = !index && stream === 'out' ? '0'.repeat(4096) : '';
        await expect(output).toHaveText(`${visit}-${stream}${suffix}`);
        if (viewport === narrowViewport && suffix) {
          const content = page.getByTestId('artifacts-tab-artifact-content');
          expect(await content.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
          for (const region of [output, content, viewer, page.locator('html')]) {
            expect(await region.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
          }
        }
      }
      if (viewport === narrowViewport) {
        await page.getByTestId('artifacts-tab-back').click();
        await expect(item).toBeVisible();
      }
    }
  }
});
