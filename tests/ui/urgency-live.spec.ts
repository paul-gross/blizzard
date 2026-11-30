import { expect, stepUntil, test } from '../harness/fixtures';

// The board and admin operate on a tenant and runner host owned by this test, never a seeded or live fleet.
test.use({ isolation: 'fresh-tenant' });

test('urgency created and reordered in admin changes ready work and retirement moves it', async ({ api, issue, runnerHost, page, wideViewport }) => {
  test.setTimeout(180000);
  const runnerId = runnerHost.runners['runner-local']!.id;
  // Register before there is work, so stepping the host cannot claim either chunk.
  for (let pass = 0; pass < 2; pass++) expect((await runnerHost.step()).outcome).toBe('completed');
  const first = (await issue('ordinary work')).chunk.chunk_id;
  const urgent = (await issue('priority work')).chunk.chunk_id;
  for (const id of [first, urgent]) expect((await api.post(`/api/chunks/${id}/promote`)).status).toBe(202);

  await page.setViewportSize(wideViewport);
  await page.goto('/admin/urgencies');
  await page.getByTestId('admin-urgencies-new').click();
  await page.getByTestId('admin-urgencies-create-field-slug').fill('expedite');
  await page.getByTestId('admin-urgencies-create-field-name').fill('Expedite');
  await page.getByTestId('admin-urgencies-create-field-mark').fill('🔥');
  await page.getByTestId('admin-urgencies-create-dialog').getByRole('button', { name: 'Create', exact: true }).click();
  await expect(page.getByTestId('admin-urgency-detail')).toContainText('Expedite');
  const list = async () => (await api.get('/api/urgencies')).body.urgencies as { urgency_id: string; slug: string; name: string; default: boolean; emoji: string | null }[];
  const created = (await list()).find((u) => u.slug === 'expedite')!;
  const standard = (await list()).find((u) => u.default)!;
  expect(created.emoji).toBe('🔥');

  // Drag the actual handle above the default row, exercising CDK's pointer interaction and the position write.
  const rows = page.locator('.urgency-item');
  const source = rows.filter({ hasText: 'expedite' });
  const target = rows.filter({ hasText: standard.slug });
  const from = (await source.locator('.drag-handle').boundingBox())!;
  const to = (await target.boundingBox())!;
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2 - 12, { steps: 4 });
  await page.mouse.move(to.x + 10, to.y + 2, { steps: 25 });
  await page.mouse.move(to.x + 10, to.y + 1, { steps: 2 });
  await page.mouse.up();
  await expect.poll(async () => (await list()).map((u) => u.slug)).toEqual(['expedite', standard.slug]);

  await page.goto('/board');
  await expect(page.getByTestId('new-hub-item')).toHaveCount(0);
  const ready = page.locator('[data-col="ready"]');
  const card = ready.locator(`[data-chunk="${urgent}"]`);
  await expect(card).toBeVisible();
  const queueBefore = await api.get('/api/queue');
  expect(queueBefore.status).toBe(200);
  const rankedIds = queueBefore.body.entries.map((entry: { chunk_id: string }) => entry.chunk_id);
  expect(rankedIds).toEqual([first, urgent]);
  await card.click();
  await expect(page.getByTestId('chunk-detail').getByTestId('chunk-urgency-menu')).toHaveCount(0);
  expect((await api.patch(`/api/chunks/${urgent}`, { data: { urgency: 'expedite' } })).status).toBe(202);
  await expect.poll(async () => (await api.get(`/api/chunks/${urgent}`)).body.urgency.slug).toBe('expedite');
  const queueAfter = await api.get('/api/queue');
  expect(queueAfter.status).toBe(200);
  expect(queueAfter.body.entries.map((entry: { chunk_id: string }) => entry.chunk_id)).toEqual(rankedIds);
  await expect(page.getByTestId('chunk-detail').getByTestId('chunk-urgency')).toHaveText('Expedite');
  await expect(card.locator('fleet-chunk-urgency')).toContainText('Expedite');
  await expect(card.locator('fleet-chunk-urgency')).toContainText('🔥');
  await expect(card.getByTestId('chunk-urgency-menu')).toHaveCount(0);
  const next = async () => (await api.get(`/api/runners/${runnerId}/next-claim`)).body.next?.chunk_id;
  await expect.poll(next).toBe(urgent);

  // Retiring through admin transfers the still-ready work to the default urgency.
  await page.goto(`/admin/urgencies/${created.urgency_id}`);
  await page.getByTestId('admin-urgency-retire').click();
  const retireDialog = page.getByRole('dialog', { name: 'Retire urgency' });
  await expect(retireDialog).toContainText('1 open chunk will be affected.');
  await expect(retireDialog.getByRole('button', { name: `Destination urgency: ${standard.slug}` })).toBeVisible();
  await retireDialog.getByRole('button', { name: 'Retire', exact: true }).click();
  await expect.poll(async () => (await api.get(`/api/chunks/${urgent}`)).body.urgency.slug).toBe(standard.slug);
  const retired = await api.get(`/api/urgencies/${created.urgency_id}`);
  expect(retired.body.retired).toBe(true);
  expect(await next()).toBe(first);
  await page.goto('/board');
  await expect(card.getByTestId('chunk-urgency-menu')).toHaveCount(0);
  await expect(card.locator('fleet-chunk-urgency')).toHaveCount(0);
  // A real stepped host follows the changed next-claim ordering, rather than merely reading the explanation.
  await stepUntil(runnerHost, async () => (await api.get(`/api/chunks/${first}`)).body.status as string, (status) => status === 'running');
  expect((await api.get(`/api/chunks/${urgent}`)).body.status).toBe('ready');
});
