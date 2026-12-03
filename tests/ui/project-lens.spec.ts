import { expect, test } from '../harness/fixtures';

// The board's project lens in a real router against the hub's own project resolution: a lensed deep link opens under
// its lens, a link naming a project by a slug it has left or by its id is rewritten in place to the current slug, and a
// link naming no project of the tenant opens the same view on All, with a notice. It mints and moves a project, so the
// test owns its tenant.
test.use({ isolation: 'fresh-tenant' });

test('test_project_lens_deep_links_resolve_in_the_browser', async ({ api, page, wideViewport }, testInfo) => {
  const suffix = testInfo.testId.replace(/[^a-z0-9]/gi, '').slice(0, 8).toLowerCase();
  const formerSlug = `glacier-${suffix}`;
  const currentSlug = `ice-shelf-${suffix}`;
  const created = await api.post('/api/projects', { data: { slug: formerSlug, name: 'Glacier', description: '' } });
  expect(created.status).toBe(201);
  const project = created.body;
  const moved = await api.patch(`/api/projects/${project.project_id}`, {
    data: { slug: currentSlug },
    headers: { 'If-Match': String(project.revision) },
  });
  expect(moved.status).toBe(200);
  expect(moved.body.slug).toBe(currentSlug);

  await page.setViewportSize(wideViewport);
  const switcher = page.getByTestId('project-switcher');
  const panel = page.getByTestId('project-switcher-panel');
  // The sidebar's project switcher names the lens on its trigger and marks it selected in its panel.
  const expectLens = async (label: string, optionTestid: string) => {
    await expect(switcher).toHaveAttribute('aria-label', `Project: ${label}`);
    await switcher.click();
    await expect(panel.getByTestId(optionTestid)).toHaveAttribute('aria-selected', 'true');
    await page.keyboard.press('Escape');
    await expect(panel).toHaveCount(0);
    await expect(switcher).toBeFocused();
  };

  // A deep link under the default project's lens opens the board there.
  await page.goto('/p/default/board');
  await expect(page.getByTestId('board-shell')).toBeVisible();
  await expect(page).toHaveURL(/\/p\/default\/board$/);
  await expect(switcher).toHaveAttribute('aria-label', /^Project: /);
  await switcher.click();
  await expect(panel.getByTestId('project-lens-default')).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Escape');

  // A slug the project has left is replaced by its current slug.
  await page.goto(`/p/${formerSlug}/board`);
  await expect(page).toHaveURL(new RegExp(`/p/${currentSlug}/board$`));
  await expect(page.getByTestId('board-shell')).toBeVisible();
  await expectLens('Glacier', `project-lens-${currentSlug}`);

  // So is the project's id.
  await page.goto(`/p/${project.project_id}/board`);
  await expect(page).toHaveURL(new RegExp(`/p/${currentSlug}/board$`));

  // A project the tenant does not hold opens the same view on All, with a notice.
  await page.goto('/p/no-such-project/board');
  await expect(page).toHaveURL(/\/board$/);
  await expect(page).not.toHaveURL(/\/p\//);
  await expect(page.getByTestId('lens-notice')).toBeVisible();
  await expectLens('All projects', 'project-lens-all');

  // The switcher's filter takes focus on open; typing narrows the choices and Enter picks the first match.
  await switcher.click();
  const filter = panel.getByRole('textbox', { name: 'Filter projects' });
  await expect(filter).toBeFocused();
  await filter.fill('Glacier');
  await expect(panel.getByRole('option')).toHaveCount(1);
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/p/${currentSlug}/board$`));
  await expect(panel).toHaveCount(0);
  await expect(switcher).toBeFocused();

  // Picking All from the panel drops the lens.
  await switcher.click();
  await panel.getByTestId('project-lens-all').click();
  await expect(page).toHaveURL(/\/board$/);
  await expect(page).not.toHaveURL(/\/p\//);
  await expect(switcher).toHaveAttribute('aria-label', 'Project: All projects');
});

test('test_a_lensed_drag_lands_between_its_visible_neighbours_past_a_hidden_chunk', async ({ api, forge, issue, repository, project, page, wideViewport }) => {
  const repo = await repository();
  const ingest = async (title: string) => (await issue(title, { repository: repo })).chunk.chunk_id;
  // A second project shares the repository, so one of its chunks can rank between the lensed project's.
  const other = await api.post('/api/projects', { data: { slug: 'moraine', name: 'Moraine', description: '' } });
  expect(other.status).toBe(201);
  for (const kind of ['source-links', 'repository-links']) expect((await api.put(`/api/projects/moraine/${kind}/${repo.name}`)).ok).toBe(true);
  const ingestElsewhere = async (title: string) => {
    const filed = await forge.createIssue(`${repo.owner}/${repo.name}`, { title });
    const ingested = await api.post('/api/chunks', { data: { tokens: [`${repo.tokenPrefix}:${filed.number}`], project: 'moraine' } });
    expect(ingested.status).toBe(201);
    return ingested.body.chunk_id as string;
  };
  const chunkA = await ingest('lensed A');
  const hidden = await ingestElsewhere('hidden H');
  const chunkB = await ingest('lensed B');
  const chunkC = await ingest('lensed C');
  const backlogOrder = async (): Promise<string[]> =>
    (await api.get('/api/backlog')).body.entries.map((entry: { chunk_id: string }) => entry.chunk_id);
  expect(await backlogOrder()).toEqual([chunkA, hidden, chunkB, chunkC]);

  await page.setViewportSize(wideViewport);
  await page.goto(`/p/${project.slug}/board`);
  const backlog = page.locator('[data-col="notready"]');
  const backlogCard = (chunkId: string) => backlog.locator(`[data-chunk="${chunkId}"]`);
  await expect(backlog.getByTestId('chunk-card')).toHaveCount(3);
  await expect(backlog.getByTestId('chunk-title-skeleton')).toHaveCount(0);

  // C is dragged over B's upper edge, between its visible neighbours A and B, with H hidden between them.
  const placed = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith('/api/backlog/placement'));
  const source = (await backlogCard(chunkC).boundingBox())!;
  const target = (await backlogCard(chunkB).boundingBox())!;
  const x = source.x + source.width / 2;
  await page.mouse.move(x, source.y + source.height / 2);
  await page.mouse.down();
  await page.mouse.move(x, source.y + source.height / 2 - 12, { steps: 4 });
  await page.mouse.move(x, target.y + 2, { steps: 25 });
  await page.mouse.move(x, target.y + 1, { steps: 2 });
  await page.mouse.up();
  await expect.poll(() => backlog.getByTestId('chunk-card').evaluateAll((cards) => cards.map((card) => card.getAttribute('data-chunk')))).toEqual([chunkA, chunkC, chunkB]);

  // The board asks for C anywhere between A and B, not beside either one, and the hub lands it strictly between them.
  expect((await placed).postDataJSON()).toEqual({
    chunk_id: chunkC,
    placement: { kind: 'between', after_chunk_id: chunkA, before_chunk_id: chunkB },
  });
  // H keeps its order against both.
  await expect.poll(async () => {
    const order = await backlogOrder();
    const at = (chunkId: string) => order.indexOf(chunkId);
    return at(chunkA) < at(chunkC) && at(chunkC) < at(chunkB) && at(chunkA) < at(hidden) && at(hidden) < at(chunkB);
  }).toBe(true);
  await expect(page.getByTestId('board-action-error')).toHaveCount(0);
});

test('proposal filters remain operable at the narrow viewport', async ({ page, narrowViewport }) => {
  await page.setViewportSize(narrowViewport);
  await page.goto('/gardening/proposals');
  // A tenant of one project stays on All.
  await expect(page).toHaveURL(/\/gardening\/proposals$/);
  const group = page.getByRole('listbox', { name: 'Proposal waiting status' });
  const selected = group.getByRole('option', { selected: true });
  await expect(selected).toHaveCount(1);
  await selected.focus();
  await page.keyboard.press('ArrowRight');
  const focused = group.locator('[role="option"]:focus');
  await expect(focused).toHaveCount(1);
  await expect(focused).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Tab');
  await expect(group.locator(':focus')).toHaveCount(0);
  expect(await page.evaluate(() => {
    const browser = globalThis as unknown as { document: { documentElement: { scrollWidth: number } }; innerWidth: number };
    return browser.document.documentElement.scrollWidth <= browser.innerWidth;
  })).toBe(true);
});
