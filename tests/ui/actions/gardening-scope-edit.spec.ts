import { expect, test } from '../../harness/fixtures';

// The gardening scope panel's description edit, a form in a dialog: a blank description is refused at the field before
// anything is sent and focuses it, and a valid one is saved through the hub and read back on the panel. It mints a
// scope, so the test owns its tenant.
test.use({ isolation: 'fresh-tenant' });

test('test_gardening_scope_edit_browser', async ({ api, page, project, wideViewport }, testInfo) => {
  const slug = `scope-${testInfo.testId.replace(/[^a-z0-9]/gi, '').slice(0, 8).toLowerCase()}`;
  expect((await api.post('/api/scopes', { data: { slug, description: 'the original beds' } })).status).toBe(201);

  await page.setViewportSize(wideViewport);
  // The whole edit runs on All: the row is keyed by its project plus its slug, and the write goes to the scope's own
  // project, not a lens.
  await page.goto('/gardening/scopes');
  await expect(page).not.toHaveURL(/\/p\//);
  await page.getByTestId(`gardening-scope-row-${project.slug}/${slug}`).click();
  await expect(page).toHaveURL(new RegExp(`/gardening/scopes/${project.slug}/${slug}$`));
  const description = page.getByTestId('gardening-scope-panel-description');
  await expect(description).toContainText('the original beds');

  await page.getByTestId('gardening-scope-panel-edit').click();
  const input = page.getByTestId('gardening-scope-panel-description-input');
  await expect(input).toHaveValue('the original beds');

  // A blank description is refused at the field, sends nothing, keeps the dialog open and focuses the input.
  await input.fill('   ');
  await page.getByTestId('gardening-scope-panel-description-save').click();
  await expect(page.getByTestId('gardening-scope-edit-dialog')).toContainText('Enter a description');
  await expect(input).toBeFocused();
  expect((await api.get('/api/scopes')).body.find((s: { slug: string }) => s.slug === slug).description).toBe(
    'the original beds',
  );

  // A valid description saves, the dialog closes, and the hub holds the trimmed text.
  await input.fill('  the replanted beds  ');
  const written = page.waitForRequest((request) => request.method() === 'PATCH' && request.url().includes('/scopes/'));
  await page.getByTestId('gardening-scope-panel-description-save').click();
  expect(new URL((await written).url()).pathname).toBe(`/api/projects/${project.slug}/scopes/${slug}`);
  await expect(input).toHaveCount(0);
  await expect(description).toContainText('the replanted beds');
  expect((await api.get('/api/scopes')).body.find((s: { slug: string }) => s.slug === slug).description).toBe(
    'the replanted beds',
  );

  // Cancel drops an unsaved draft: reopening finds the saved text.
  await page.getByTestId('gardening-scope-panel-edit').click();
  await input.fill('half-typed');
  await page.getByTestId('gardening-scope-panel-description-cancel').click();
  await expect(input).toHaveCount(0);
  await page.getByTestId('gardening-scope-panel-edit').click();
  await expect(input).toHaveValue('the replanted beds');

  // Someone else moves the scope while the dialog is open: the save is refused on the form line, their write stands
  // and the typed text stays.
  await input.fill('my version of the beds');
  const theirs = await api.patch(`/api/projects/${project.slug}/scopes/${slug}`, {
    data: { description: 'their version of the beds' },
  });
  expect(theirs.status).toBe(200);
  await page.getByTestId('gardening-scope-panel-description-save').click();
  await expect(page.getByTestId('gardening-scope-panel-description-line')).not.toBeEmpty();
  await expect(input).toHaveValue('my version of the beds');
  expect((await api.get('/api/scopes')).body.find((s: { slug: string }) => s.slug === slug).description).toBe(
    'their version of the beds',
  );

  // The refused save disabled the focused Save button; focus comes back into the dialog, so Escape closes it.
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('gardening-scope-edit-dialog')).toHaveCount(0);
});
