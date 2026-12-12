import { expect, test } from '../harness/fixtures';

test.use({ isolation: 'fresh-tenant' });

test('repository Overview and project cards show read-only checks at their own scope', async ({
  api, page, project, repository, wideViewport,
}) => {
  await page.setViewportSize(wideViewport);
  const repo = await repository();
  const headers = { 'If-Match': '0' };
  const data = { slug: 'test', command: 'echo "base"' };
  expect((await api.post(`/api/repositories/${repo.name}/checks`, { headers, data })).status).toBe(201);
  expect((await api.post(`/api/projects/${project.slug}/repository-links/${repo.name}/checks`, {
    headers, data: { slug: 'lint', command: 'echo lint' },
  })).status).toBe(201);
  await page.goto(`/setup/repositories/${repo.name}`);
  const overview = page.getByTestId('repository-checks-overview');
  await expect(overview.locator('pre')).toHaveText(data.command);
  await expect(overview).toContainText('always');
  await expect(page.getByRole('button', { name: /^checks$/i })).toHaveCount(0);
  await page.goto(`/setup/projects/${project.slug}`);
  await page.getByTestId('admin-projects-tab-repositories').click();
  await expect(page.getByText('Checks: lint, test', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: /^checks\b/i })).toHaveCount(0);
});
