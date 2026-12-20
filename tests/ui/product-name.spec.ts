import { expect, test } from '../harness/fixtures';

// The names both served apps carry, against a hub and a runner host, with data of the old name beside them. It adds a
// runner host and a project, so the test owns its tenant.
test.use({ isolation: 'fresh-tenant' });

test('test_the_runner_panel_names_the_product_and_its_role_before_and_after_it_boots', async ({ runnerHost, page, browser, wideViewport, narrowViewport }) => {
  const url = `${runnerHost.url}/board`;
  for (const viewport of [wideViewport, narrowViewport]) {
    await page.setViewportSize(viewport);
    await page.goto(url);
    await expect(page).toHaveTitle(/^Winter Fleet runner/);
    await expect(page.getByRole('banner', { name: 'Winter Fleet runner' })).toBeVisible();
  }

  const unbooted = await browser.newContext({ javaScriptEnabled: false });
  const before = await unbooted.newPage();
  await before.goto(url);
  await expect(before.getByRole('status')).toHaveText('Loading Winter Fleet runner…');
  await unbooted.close();
});
