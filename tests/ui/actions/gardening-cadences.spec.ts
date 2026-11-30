import { type Clock, expect, test, type Wire } from '../../harness/fixtures';

// The Cadences tab on a fresh hub, on the controlled clock: the board reads a cadence agents created through the hub,
// with a chore over every linked scope, then a second chore naming a scope the project lacks and one it keeps but never
// linked to the routine — the lacking one has no errand to stop, so the unlinked one's errand is the one stopped — and
// the next moment moving with the clock once the board reads the cadence again. The browser renders local time, so it runs in
// UTC; every instant asserted is read from the clock, and nothing waits on the machine's time.
test.use({ isolation: 'fresh-hub', clockMode: 'controlled', timezoneId: 'UTC' });

const GRAPH = 'garden-routine';
const DAY = 24 * 60 * 60;

/** The first instant at 20:00 UTC strictly after `after`. */
function nextEvening(after: Date): Date {
  const at = new Date(after.getTime());
  at.setUTCHours(20, 0, 0, 0);
  if (at.getTime() <= after.getTime()) at.setUTCDate(at.getUTCDate() + 1);
  return at;
}

/** The next evening after the clock's instant, as the board writes an instant in UTC: `2026/11/06 20:00:00`. */
function eveningAfter(clock: Pick<Clock, 'now'>): string {
  const at = nextEvening(clock.now());
  const pad = (v: number): string => `${v}`.padStart(2, '0');
  return `${at.getUTCFullYear()}/${pad(at.getUTCMonth() + 1)}/${pad(at.getUTCDate())} 20:00:00`;
}

test('test_gardening_cadences_browser', async ({ api, clock, page, project, wideViewport }) => {
  const routine = await api.post(`/api/projects/${project.slug}/routines`, {
    data: { slug: 'sweep', graph_name: GRAPH, default_scope_slug: 'north' },
  });
  expect(routine.status, JSON.stringify(routine.body)).toBe(201);
  const routineId = (routine.body as Wire.RoutineView).routine_id;
  for (const slug of ['north', 'south']) {
    const scope = await api.post(`/api/projects/${project.slug}/scopes`, { data: { slug, description: `the ${slug} beds` } });
    expect(scope.status, JSON.stringify(scope.body)).toBe(201);
    expect((await api.put(`/api/routines/${routineId}/scopes/${slug}`)).status).toBe(204);
  }

  await page.setViewportSize(wideViewport);
  await page.goto(`/p/${project.slug}/gardening/cadences`);
  await expect(page.getByTestId('gardening-cadences-empty')).toBeVisible();

  // The cadence, with a chore over every linked scope, is made through the hub; the board reads it.
  const made = await api.post(`/api/projects/${project.slug}/cadences`, {
    data: {
      slug: 'evening',
      name: 'Evening sweep',
      schedule: { cron: '0 20 * * *', zone: 'UTC' },
      chores: [{ key: 'every', routine: 'sweep', scopes: 'all' }],
    },
  });
  expect(made.status, JSON.stringify(made.body)).toBe(201);
  await page.reload();
  await page.getByTestId('gardening-cadence-row-evening').click();
  await expect(page).toHaveURL(new RegExp(`/p/${project.slug}/gardening/cadences/evening$`));
  await expect(page.getByTestId('gardening-cadence-row-evening')).toContainText('Evening sweep');
  const panel = page.getByTestId('gardening-cadence-panel');
  await expect(panel.getByTestId('gardening-cadence-panel-rhythm')).toContainText('0 20 * * * UTC');
  await expect(panel.getByTestId('gardening-cadence-panel-moment')).toContainText(eveningAfter(clock));
  await expect(page.getByTestId('gardening-cadence-chore-every')).toContainText('all scopes');
  for (const slug of ['north', 'south']) {
    await expect(page.getByTestId(`gardening-cadence-errand-every-${slug}`)).toContainText('waiting');
  }

  // A third scope the project keeps but the routine never links.
  const west = await api.post(`/api/projects/${project.slug}/scopes`, { data: { slug: 'west', description: 'the west beds' } });
  expect(west.status, JSON.stringify(west.body)).toBe(201);

  // A second chore naming that scope and one the project lacks, seeded over the API: both need attention, and the
  // errand over the unlinked scope is stopped.
  const listed = await api.get(`/api/projects/${project.slug}/cadences`);
  expect(listed.status, JSON.stringify(listed.body)).toBe(200);
  const cadence = (listed.body as Wire.CadenceView[]).find((c) => c.slug === 'evening')!;
  const chores = cadence.chores.map(({ key, routine, scopes, mode, promote, note }) => ({ key, routine, scopes, mode, promote, note }));
  const edited = await api.patch(`/api/cadences/${cadence.cadence_id}`, {
    data: { chores: [...chores, { key: 'lost', routine: 'sweep', scopes: ['west', 'nowhere'] }] },
  });
  expect(edited.status, JSON.stringify(edited.body)).toBe(200);

  await page.reload();
  const stopped = page.getByTestId('gardening-cadence-errand-lost-west');
  await expect(stopped).toContainText('stopped');
  await expect(stopped).toContainText('the scope is not linked to the routine');
  await expect(page.getByTestId('gardening-cadence-errand-lost-nowhere')).toHaveCount(0);
  await expect(page.getByTestId('gardening-cadence-panel-attention')).toContainText('the scope does not exist');
  await expect(page.getByTestId('gardening-cadence-attention-evening')).toBeVisible();

  // Two days on, the board reads the cadence again and its next moment has moved with the clock.
  const before = eveningAfter(clock);
  await clock.advance(2 * DAY);
  const after = eveningAfter(clock);
  expect(after).not.toBe(before);
  await page.reload();
  await expect(panel.getByTestId('gardening-cadence-panel-moment')).toContainText(after);
});

test('test_gardening_cadence_form_refusals_browser', async ({ api, page, project, wideViewport }) => {
  const made = await api.post(`/api/projects/${project.slug}/cadences`, {
    data: { slug: 'evening', schedule: { cron: '0 20 * * *', zone: 'UTC' } },
  });
  expect(made.status, JSON.stringify(made.body)).toBe(201);
  const cadenceId = (made.body as Wire.CadenceView).cadence_id;

  const patches: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().includes('/cadences/')) patches.push(request.url());
  });
  const field = (testid: string) => page.locator('fleet-kit-field', { has: page.getByTestId(testid) });

  await page.setViewportSize(wideViewport);
  await page.goto(`/p/${project.slug}/gardening/cadences/evening`);
  await expect(page.getByTestId('gardening-cadence-panel')).toBeVisible();

  // The edit opens in a dialog; a zone left without its cron is refused on the board, and nothing is sent.
  await page.getByTestId('gardening-cadence-panel-edit').click();
  const dialog = page.getByTestId('gardening-cadence-edit-dialog');
  await expect(dialog.getByTestId('gardening-cadence-edit')).toBeVisible();
  await page.getByTestId('gardening-cadence-edit-cron').fill('');
  await page.getByTestId('gardening-cadence-edit-save').click();
  await expect(field('gardening-cadence-edit-zone')).toContainText('A schedule needs both a cron and a zone');
  expect(patches).toHaveLength(0);
  // Cancel closes the dialog without a write.
  await page.getByTestId('gardening-cadence-edit-cancel').click();
  await expect(page.getByTestId('gardening-cadence-edit')).toHaveCount(0);
  expect(patches).toHaveLength(0);

  // An edit raced by another write is refused at the form, keeping what was typed; the other write stands.
  await page.getByTestId('gardening-cadence-panel-edit').click();
  await page.getByTestId('gardening-cadence-edit-name').fill('Evening sweep');
  const raced = await api.patch(`/api/cadences/${cadenceId}`, { data: { spacing: '1d' } });
  expect(raced.status, JSON.stringify(raced.body)).toBe(200);
  await page.getByTestId('gardening-cadence-edit-save').click();
  await expect(page.getByTestId('gardening-cadence-edit-line')).toBeVisible();
  await expect(page.getByTestId('gardening-cadence-edit-name')).toHaveValue('Evening sweep');
  const held = await api.get(`/api/projects/${project.slug}/cadences`);
  const stored = (held.body as Wire.CadenceView[]).find((c) => c.slug === 'evening')!;
  expect(stored.name).toBe('evening');
  expect(stored.spacing_minutes).toBe(24 * 60);

  // Cancel, then Edit again, starts from the fresh read and saves cleanly.
  await page.getByTestId('gardening-cadence-edit-cancel').click();
  await page.getByTestId('gardening-cadence-panel-edit').click();
  await page.getByTestId('gardening-cadence-edit-name').fill('Evening sweep');
  await page.getByTestId('gardening-cadence-edit-save').click();
  await expect(page.getByTestId('gardening-cadence-edit')).toHaveCount(0);
  await expect(page.getByTestId('gardening-cadence-row-evening')).toContainText('Evening sweep');
  const saved = await api.get(`/api/projects/${project.slug}/cadences`);
  expect((saved.body as Wire.CadenceView[]).find((c) => c.slug === 'evening')!.name).toBe('Evening sweep');
});

test('test_gardening_chore_form_refusals_browser', async ({ api, page, project, wideViewport }) => {
  const made = await api.post(`/api/projects/${project.slug}/cadences`, {
    data: {
      slug: 'evening',
      schedule: { cron: '0 20 * * *', zone: 'UTC' },
      chores: [{ key: 'nightly', routine: 'sweep', scopes: 'all' }],
    },
  });
  expect(made.status, JSON.stringify(made.body)).toBe(201);
  const cadenceId = (made.body as Wire.CadenceView).cadence_id;

  const patches: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().includes('/cadences/')) patches.push(request.url());
  });
  const field = (testid: string) => page.locator('fleet-kit-field', { has: page.getByTestId(testid) });
  const storedChores = async () => {
    const held = await api.get(`/api/projects/${project.slug}/cadences`);
    return (held.body as Wire.CadenceView[]).find((c) => c.slug === 'evening')!.chores;
  };

  await page.setViewportSize(wideViewport);
  await page.goto(`/p/${project.slug}/gardening/cadences/evening`);
  await expect(page.getByTestId('gardening-cadence-panel')).toBeVisible();

  // The chore edit opens in a dialog; a blank routine is refused on its field, which takes focus, and nothing is sent.
  await page.getByTestId('gardening-cadence-chore-edit-nightly').click();
  await expect(page.getByTestId('gardening-chore-edit-dialog-nightly')).toBeVisible();
  await page.getByTestId('gardening-chore-edit-nightly-routine').fill('');
  await page.getByTestId('gardening-chore-edit-nightly-save').click();
  await expect(field('gardening-chore-edit-nightly-routine')).toContainText('required');
  await expect(page.getByTestId('gardening-chore-edit-nightly-routine')).toBeFocused();
  expect(patches).toHaveLength(0);
  await page.getByTestId('gardening-chore-edit-nightly-cancel').click();
  await expect(page.getByTestId('gardening-chore-edit-nightly')).toHaveCount(0);

  // An edit raced by another write is refused on the form line, keeping what was typed; the other write stands.
  await page.getByTestId('gardening-cadence-chore-edit-nightly').click();
  await page.getByTestId('gardening-chore-edit-nightly-note').fill('typed');
  const raced = await api.patch(`/api/cadences/${cadenceId}`, { data: { spacing: '1d' } });
  expect(raced.status, JSON.stringify(raced.body)).toBe(200);
  await page.getByTestId('gardening-chore-edit-nightly-save').click();
  await expect(page.getByTestId('gardening-chore-edit-nightly-line')).toBeVisible();
  await expect(page.getByTestId('gardening-chore-edit-nightly-note')).toHaveValue('typed');
  expect((await storedChores()).map((c) => c.note)).toEqual([null]);

  // Cancel, then Edit again, starts from the fresh read and saves cleanly.
  await page.getByTestId('gardening-chore-edit-nightly-cancel').click();
  await page.getByTestId('gardening-cadence-chore-edit-nightly').click();
  await page.getByTestId('gardening-chore-edit-nightly-note').fill('typed');
  await page.getByTestId('gardening-chore-edit-nightly-save').click();
  await expect(page.getByTestId('gardening-chore-edit-nightly')).toHaveCount(0);
  expect((await storedChores()).map((c) => c.note)).toEqual(['typed']);
});
