import { expect, test, type Wire } from '../../harness/fixtures';

// The Routines tab on a fresh hub: the board reads a routine agents created through the hub and offers no create flow,
// and its graph and default urgency are edited in a dialog through the shared form path — a blank required field shows
// its error before any request, a hub refusal lands on its field with what was typed kept, and an edit made against a
// routine someone else changed since it opened is refused at form level.
test.use({ isolation: 'fresh-hub' });

const GRAPH = 'garden-routine';

test('test_gardening_routines_browser', async ({ api, page, project, wideViewport, narrowViewport }) => {
  const scope = await api.post(`/api/projects/${project.slug}/scopes`, { data: { slug: 'north', description: 'the north beds' } });
  expect(scope.status, JSON.stringify(scope.body)).toBe(201);
  const made = await api.post(`/api/projects/${project.slug}/routines`, {
    data: { slug: 'nightly', graph_name: GRAPH, default_scope_slug: 'north' },
  });
  expect(made.status, JSON.stringify(made.body)).toBe(201);
  const routine = made.body as Wire.RoutineView;

  await page.setViewportSize(wideViewport);
  await page.goto(`/p/${project.slug}/gardening/routines`);
  await expect(page.getByTestId('gardening-routine-row-nightly')).toBeVisible();
  await page.getByTestId('gardening-routine-row-nightly').click();
  await expect(page).toHaveURL(new RegExp(`/p/${project.slug}/gardening/routines/nightly$`));

  const patches: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().includes('/api/routines/')) patches.push(request.url());
  });
  const field = (testid: string) => page.locator('fleet-kit-field', { has: page.getByTestId(testid) });

  // The default urgency is read on the record; it is edited only in the dialog, alongside the graph.
  const panel = page.getByTestId('gardening-routine-panel');
  await expect(page.getByTestId('gardening-routine-urgency-select')).toHaveCount(0);
  await panel.getByTestId('gardening-routine-panel-edit').click();
  const dialog = page.getByTestId('gardening-routine-edit-dialog');
  await expect(dialog.getByTestId('gardening-routine-urgency-select')).toBeVisible();

  // A blank graph shows its error before any request is sent.
  const graph = dialog.getByTestId('gardening-routine-panel-graph-input');
  await graph.fill('');
  await dialog.getByTestId('gardening-routine-edit-save').click();
  await expect(field('gardening-routine-panel-graph-input')).toContainText(/required/i);
  expect(patches).toHaveLength(0);

  // An unresolved graph is the hub's to refuse: the refusal lands on the graph field, and the draft is kept.
  await graph.fill('no-such-graph');
  await dialog.getByTestId('gardening-routine-edit-save').click();
  await expect(graph).toBeFocused();
  await expect(graph).toHaveValue('no-such-graph');
  expect(patches).toHaveLength(1);

  // A stale edit is refused at form level: the routine changes after the edit opened.
  const renamed = await api.patch(`/api/routines/${routine.routine_id}`, { data: { name: 'Nightly sweep' } });
  expect(renamed.status, JSON.stringify(renamed.body)).toBe(200);
  // A refusal on the field blocks a resubmit until the value changes, so retype before saving.
  await graph.fill('other-no-such-graph');
  await dialog.getByTestId('gardening-routine-edit-save').click();
  await expect(dialog.getByTestId('gardening-routine-edit-line')).toBeVisible();
  await expect(graph).toHaveValue('other-no-such-graph');

  // The dialog holds at the narrow viewport.
  await page.setViewportSize(narrowViewport);
  await expect(dialog.getByTestId('gardening-routine-edit-save')).toBeVisible();
  const urgencies = (await api.get('/api/urgencies')).body.urgencies as { name: string; default: boolean; retired: boolean }[];
  const defaultName = urgencies.find((urgency) => urgency.default && !urgency.retired)?.name;
  expect(defaultName).toBeTruthy();
  await expect(dialog.getByTestId('gardening-routine-urgency-select')).toContainText(`Tenant default (${defaultName})`);
  const overflow = await page.evaluate<number>('document.documentElement.scrollWidth - document.documentElement.clientWidth');
  expect(overflow).toBeLessThanOrEqual(0);

  // Cancel closes the dialog and nothing more is written.
  await dialog.getByTestId('gardening-routine-edit-cancel').click();
  await expect(page.getByTestId('gardening-routine-edit-dialog')).toHaveCount(0);
  const held = await api.get(`/api/routines/${routine.routine_id}`);
  expect((held.body as Wire.RoutineView).graph_name).toBe(GRAPH);
});
