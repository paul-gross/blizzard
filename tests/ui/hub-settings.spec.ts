import { expect, test } from '../harness/fixtures';

test.use({ isolation: 'fresh-hub' });

test('hub operator edits a sweep interval', async ({ page, api, wideViewport }) => {
  await page.setViewportSize(wideViewport);
  await page.goto('/settings/hub');
  await expect(page.getByTestId('settings-tab-hub-settings')).toBeVisible();
  const field = 'hub-setting-egress.sweep_seconds';
  // Type the interval in seconds, whichever unit the page first shows it in.
  await page.getByTestId(`${field}-input-unit`).click();
  await page.getByTestId(`${field}-input-unit-1`).click();
  await expect(page.getByTestId(`${field}-input-unit`)).toContainText('seconds');
  await expect(page.getByTestId(`${field}-input`)).toHaveValue('60');
  await page.getByTestId(`${field}-input`).fill('75');
  await expect(page.getByTestId('hub-settings-unsaved')).toHaveText('1 unsaved change');
  await page.getByTestId('hub-settings-save').click();
  await expect(page.getByTestId('hub-settings-unsaved')).toHaveText('No unsaved changes');
  await expect(page.getByTestId(`${field}-status`)).toHaveText('Custom');
  const read = await api.get('/api/admin/settings');
  expect(read.body.settings.find((row: { key: string }) => row.key === 'egress.sweep_seconds').value).toBe(75);
  await page.getByTestId('hub-settings-tab-revisions').click();
  const row = page.getByTestId(`hub-settings-revision-${read.body.revision}`);
  await expect(page.getByRole('listitem', { name: `Revision ${read.body.revision}` }).filter({ has: row })).toBeVisible();
  await expect(page.getByTestId(`hub-settings-revision-${read.body.revision}-number`)).toHaveText(`r${read.body.revision}`);
  await expect(page.getByTestId(`hub-settings-revision-${read.body.revision}-op`)).toHaveText('edit');
});
