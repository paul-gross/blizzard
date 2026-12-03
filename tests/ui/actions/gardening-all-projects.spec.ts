import { expect, RUNNER_VERSION, test, type FleetClient, type HubApi } from '../../harness/fixtures';

// The Gardening area on All, against a tenant of two projects that hold same-slug scopes, routines and cadences, operator
// proposals, a run each and the findings those runs minted. A bare /gardening stays on All and opens Proposals with both
// projects' records; every tab loads with no failed `/api` read; a same-slug record opens by its project's route, and a
// link from one record to another keeps the project; the findings filters narrow through the chosen record's project;
// the runs, findings, scopes, proposals and every detail header carry their project's labelled swatch, and the rows its
// tint, on All and nowhere under a lens; the findings routine and scope options and the chosen trigger are marked too,
// and under a lens are not; the routine's graph, the tenant's, carries no marker; and a lens switch keeps the tab, drops
// the record and narrows every tab. The routines' graph is the packaged garden
// routine, so the spec rides the actions hub; the runs mint with no runner of their own, and `fleet` claims and
// completes each with a delta, as a real runner would. It mints projects and runs, so the test owns its tenant.
test.use({ isolation: 'fresh-tenant' });

const PROJECTS = [
  { slug: 'garden-one', name: 'Garden One' },
  { slug: 'garden-two', name: 'Garden Two' },
] as const;

interface Seeded {
  readonly slug: string;
  readonly scopeDescription: string;
  readonly routineId: string;
  readonly proposalId: string;
  readonly chunkId: string;
  readonly findingIds: readonly string[];
}

/** One project's garden: a scope, a routine and a cadence sharing the other project's slugs, an operator proposal. */
async function sow(api: HubApi, slug: string, name: string): Promise<Omit<Seeded, 'chunkId' | 'findingIds'>> {
  expect((await api.post('/api/projects', { data: { slug, name, description: '' } })).status).toBe(201);
  const scopeDescription = `${name}'s web beds`;
  const scope = await api.post(`/api/projects/${slug}/scopes`, { data: { slug: 'web', description: scopeDescription } });
  expect(scope.status, JSON.stringify(scope.body)).toBe(201);
  const routine = await api.post(`/api/projects/${slug}/routines`, {
    data: { slug: 'nightly', graph_name: 'garden-routine', default_scope_slug: 'web' },
  });
  expect(routine.status, JSON.stringify(routine.body)).toBe(201);
  const routineId = routine.body.routine_id as string;
  expect((await api.put(`/api/routines/${routineId}/scopes/web`)).status).toBe(204);
  const cadence = await api.post(`/api/projects/${slug}/cadences`, {
    data: {
      slug: 'evening',
      name: `${name} evening`,
      schedule: { cron: '0 20 * * *', zone: 'UTC' },
      chores: [{ key: 'every', routine: 'nightly', scopes: 'all' }],
    },
  });
  expect(cadence.status, JSON.stringify(cadence.body)).toBe(201);
  const proposal = await api.post(`/api/projects/${slug}/garden-proposals`, {
    data: { title: `${name} handoff`, class: 'handoff', body: `${name}'s proposal body` },
  });
  expect(proposal.status, JSON.stringify(proposal.body)).toBe(201);
  return { slug, scopeDescription, routineId, proposalId: proposal.body.proposal_id as string };
}

/**
 * Mints a run of `routineId` over scope `web` and walks it to delivery as a runner would: claim and complete survey and
 * reconcile, the delta adding one finding at `locus`. Resolves with the run's chunk id.
 */
async function sweep(api: HubApi, runner: FleetClient, seq: { next: number }, routineId: string, locus: string): Promise<string> {
  const run = await api.post(`/api/routines/${routineId}/run`, { data: { scope_slug: 'web', mode: 'full', note: 'sweep' } });
  expect(run.status, JSON.stringify(run.body)).toBe(201);
  const chunkId = run.body.chunk_id as string;
  expect((await api.post(`/api/chunks/${chunkId}/promote`)).status).toBe(202);
  const delta = {
    name: 'delta',
    kind: 'asset',
    attached: true,
    content: JSON.stringify({
      scope: 'web',
      revisions: {},
      measurement: 'ui sweep',
      findings: [{ op: 'add', class: 'stale-docstring', locus, summary: `weed at ${locus}` }],
    }),
  };
  // One claim holds the run's lease; each completion answers with the next node's envelope.
  const claim = await runner.post('/api/fleet/routes', { data: { chunk_id: chunkId, workspace_id: 'w1', environment_ids: ['e'] } });
  expect(claim.status, JSON.stringify(claim.body)).toBe(201);
  const epoch = 1;
  const lease = await runner.post('/api/fleet/events', {
    data: { facts: [{ seq: seq.next++, kind: 'lease.minted', payload: { chunk_id: chunkId, epoch } }] },
  });
  expect(lease.status, JSON.stringify(lease.body)).toBe(200);
  let envelope = claim.body.envelope;
  const steps: [string, object[]][] = [
    ['found', [{ name: 'survey', kind: 'asset', content: '{}', attached: true }, delta]],
    ['nothing-to-propose', [delta]],
  ];
  for (const [choice, artifacts] of steps) {
    const done = await runner.post(`/api/fleet/chunks/${chunkId}/completions`, {
      data: { choice, epoch, from_node_id: envelope.node.node_id, artifacts },
    });
    expect(done.status, JSON.stringify(done.body)).toBe(200);
    envelope = done.body.next_envelope;
  }
  await expect
    .poll(async () => (await api.get(`/api/chunks/${chunkId}`)).body.current_node_name, { timeout: 60_000 })
    .not.toBe('deliver');
  return chunkId;
}

test('test_gardening_all_projects_browser', async ({ api, fleet, page, wideViewport }) => {
  expect((await api.post('/api/graphs/sync')).status).toBe(200);
  const gardens = [];
  for (const { slug, name } of PROJECTS) gardens.push(await sow(api, slug, name));
  // The runner serves both projects, so it can claim a run of either.
  const runner = await fleet('r1', { projects: PROJECTS.map(({ slug }) => slug) });
  const registered = await runner.post('/api/fleet/runners', {
    data: { name: 'r1', version: RUNNER_VERSION, workspace_id: 'w1', capabilities: [{ harness_id: 'claude', default: true }] },
  });
  expect(registered.status).toBe(201);
  const seq = { next: 1 };

  const seeded: Seeded[] = [];
  for (const garden of gardens) {
    const { slug } = garden;
    const chunkId = await sweep(api, runner, seq, garden.routineId, `src/${slug}.py:1`);
    const findings = await api.get('/api/findings', { params: { project: slug } });
    expect(findings.status).toBe(200);
    const findingIds = (findings.body.findings as { finding_id: string }[]).map((finding) => finding.finding_id);
    expect(findingIds).toHaveLength(1);
    seeded.push({ ...garden, chunkId, findingIds });
  }
  const [one, two] = seeded as [Seeded, Seeded];

  const failures: string[] = [];
  page.on('response', (response) => {
    if (response.status() >= 400 && response.url().includes('/api/')) failures.push(`${response.status()} ${response.url()}`);
  });
  const tab = (name: string) => page.getByTestId(`gardening-tab-${name}`);
  const nameOf = (slug: string) => PROJECTS.find((project) => project.slug === slug)!.name;
  /** A record's project swatch inside `testid`: an image named for the project. */
  const swatchIn = (testid: string, project: string) => page.getByTestId(testid).getByRole('img', { name: nameOf(project), exact: true });
  /** A list row on All: marked with its project's swatch and tinted. */
  const expectMarked = async (testid: string, project: string) => {
    await expect(swatchIn(testid, project)).toHaveCount(1);
    await expect(page.getByTestId(testid)).toHaveClass(/tinted/);
  };

  await page.setViewportSize(wideViewport);

  // A bare /gardening stays on All and opens Proposals with both projects' records.
  await page.goto('/gardening');
  await expect(page).toHaveURL(/\/gardening\/proposals(\/gprop_\w+)?$/);
  await expect(page.getByTestId('gardening-subnav')).toBeVisible();
  await expect(page.getByTestId(`gardening-proposal-row-${one.proposalId}`)).toBeVisible();
  await expect(page.getByTestId(`gardening-proposal-row-${two.proposalId}`)).toBeVisible();
  await expectMarked(`gardening-proposal-row-${one.proposalId}`, one.slug);
  await expectMarked(`gardening-proposal-row-${two.proposalId}`, two.slug);
  await page.getByTestId(`gardening-proposal-row-${two.proposalId}`).click();
  await expect(swatchIn('gardening-proposal-case', two.slug)).toBeVisible();

  // Scopes: two same-slug rows; selecting the second opens its own project's scope.
  await tab('scopes').click();
  await expect(page.getByTestId('gardening-scope-row-garden-one/web')).toBeVisible();
  await expectMarked('gardening-scope-row-garden-one/web', one.slug);
  await expectMarked('gardening-scope-row-garden-two/web', two.slug);
  await page.getByTestId('gardening-scope-row-garden-two/web').click();
  await expect(page).toHaveURL(/\/gardening\/scopes\/garden-two\/web$/);
  await expect(page.getByTestId('gardening-scope-panel-description')).toContainText(two.scopeDescription);
  await expect(swatchIn('gardening-scope-panel', two.slug)).toBeVisible();
  await expect(page.getByTestId('gardening-scope-row-garden-two/web')).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('gardening-scope-row-garden-one/web')).toHaveAttribute('aria-selected', 'false');
  await page.getByTestId('gardening-scope-row-garden-one/web').click();
  await expect(page).toHaveURL(/\/gardening\/scopes\/garden-one\/web$/);
  await expect(page.getByTestId('gardening-scope-panel-description')).toContainText(one.scopeDescription);

  // Cadences: following a chore's routine link from the second project's cadence opens that project's routine.
  await tab('cadences').click();
  await expectMarked('gardening-cadence-row-garden-one/evening', one.slug);
  await expectMarked('gardening-cadence-row-garden-two/evening', two.slug);
  await page.getByTestId('gardening-cadence-row-garden-two/evening').click();
  await expect(page).toHaveURL(/\/gardening\/cadences\/garden-two\/evening$/);
  await expect(swatchIn('gardening-cadence-panel', two.slug)).toBeVisible();
  await page.getByTestId('gardening-cadence-chore-every').getByRole('link').first().click();
  await expect(page).toHaveURL(/\/gardening\/routines\/garden-two\/nightly$/);
  await expect(page.getByTestId('gardening-routine-row-garden-two/nightly')).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('gardening-routine-row-garden-one/nightly')).toHaveAttribute('aria-selected', 'false');
  await expect(page.getByTestId('gardening-routine-record')).toBeVisible();
  await expectMarked('gardening-routine-row-garden-one/nightly', one.slug);
  await expectMarked('gardening-routine-row-garden-two/nightly', two.slug);
  await expect(swatchIn('gardening-routine-record', two.slug)).toBeVisible();
  // The routine's graph is the tenant's: its link carries no marker, so the header's is the record's only swatch.
  await expect(page.getByTestId('gardening-routine-graph-link')).toBeVisible();
  await expect(page.getByTestId('gardening-routine-record').locator('fleet-kit-swatch')).toHaveCount(1);

  // Runs: both projects' runs, each opening in place.
  await tab('runs').click();
  await expect(page.getByTestId(`gardening-run-row-${one.chunkId}`)).toBeVisible();
  await expectMarked(`gardening-run-row-${one.chunkId}`, one.slug);
  await expectMarked(`gardening-run-row-${two.chunkId}`, two.slug);
  await page.getByTestId(`gardening-run-row-${two.chunkId}`).click();
  await expect(page).toHaveURL(new RegExp(`/gardening/runs/${two.chunkId}$`));
  await expect(page.getByTestId('gardening-run-delta')).toBeVisible();
  await expect(swatchIn('gardening-run-delta-meta', two.slug)).toBeVisible();

  // Findings: both projects' findings; a finding opens in place.
  await tab('findings').click();
  await expect(page.getByTestId(`gardening-finding-row-${one.findingIds[0]}`)).toBeVisible();
  await expect(page.getByTestId(`gardening-finding-row-${two.findingIds[0]}`)).toBeVisible();
  await expectMarked(`gardening-finding-row-${one.findingIds[0]}`, one.slug);
  await expectMarked(`gardening-finding-row-${two.findingIds[0]}`, two.slug);
  await page.getByTestId(`gardening-finding-row-${two.findingIds[0]}`).click();
  await expect(page).toHaveURL(new RegExp(`/gardening/findings/${two.findingIds[0]}$`));
  await expect(page.getByTestId('gardening-finding-panel')).toBeVisible();
  await expect(swatchIn('gardening-finding-panel', two.slug)).toBeVisible();

  // Choosing a routine narrows the read to its project, and the scope list then offers only that project's scope.
  await page.getByTestId('gardening-findings-routine-filter').click();
  // Both same-named routine options are marked, each with its own project's swatch.
  await expect(swatchIn(`gardening-findings-routine-item-${one.slug}/nightly`, one.slug).or(swatchIn(`gardening-findings-routine-item-${two.slug}/nightly`, two.slug))).toHaveCount(2);
  await expect(page.locator('.popup').getByRole('img', { name: nameOf(one.slug), exact: true })).toHaveCount(1);
  await expect(page.locator('.popup').getByRole('img', { name: nameOf(two.slug), exact: true })).toHaveCount(1);
  const narrowed = page.waitForRequest((request) => request.url().includes('/api/findings') && request.url().includes('project='));
  await page.getByTestId(`gardening-findings-routine-item-${one.slug}/nightly`).or(page.getByTestId(`gardening-findings-routine-item-${two.slug}/nightly`)).first().click();
  const chosen = new URL(page.url()).searchParams.get('routine');
  expect(chosen === 'garden-one/nightly' || chosen === 'garden-two/nightly', `routine filter value ${chosen}`).toBe(true);
  const [chosenProject, otherProject] = chosen === 'garden-one/nightly' ? [one, two] : [two, one];
  expect(new URL((await narrowed).url()).searchParams.get('project')).toBe(chosenProject.slug);
  await expect(page.getByTestId(`gardening-finding-row-${chosenProject.findingIds[0]}`)).toBeVisible();
  await expect(page.getByTestId(`gardening-finding-row-${otherProject.findingIds[0]}`)).toHaveCount(0);
  // The chosen routine's trigger carries its project's swatch, and its accessible name too.
  await expect(swatchIn('gardening-findings-routine-filter', chosenProject.slug)).toHaveCount(1);
  await expect(page.getByTestId('gardening-findings-routine-filter')).toHaveAccessibleName(new RegExp(`\\(${nameOf(chosenProject.slug)}\\)`));
  await page.getByTestId('gardening-findings-scope-filter').click();
  await expect(page.getByTestId(`gardening-findings-scope-item-${chosenProject.slug}/web`)).toHaveCount(1);
  await expect(swatchIn(`gardening-findings-scope-item-${chosenProject.slug}/web`, chosenProject.slug)).toHaveCount(1);
  await page.keyboard.press('Escape');

  // A lens switch keeps the tab, drops the record and narrows every tab.
  await tab('scopes').click();
  await page.getByTestId('gardening-scope-row-garden-two/web').click();
  await page.getByTestId('project-switcher').click();
  await page.getByTestId('project-lens-garden-one').click();
  await expect(page).toHaveURL(/\/p\/garden-one\/gardening\/scopes(\/web)?$/);
  await expect(page.getByTestId('gardening-scope-row-web')).toHaveCount(1);
  const narrowedTabs: [string, string, string, string][] = [
    ['scopes', 'gardening-scope-row-web', '', 'gardening-scope-panel'],
    ['routines', 'gardening-routine-row-nightly', '', 'gardening-routine-record'],
    ['cadences', 'gardening-cadence-row-evening', '', 'gardening-cadence-panel'],
    ['runs', `gardening-run-row-${one.chunkId}`, `gardening-run-row-${two.chunkId}`, 'gardening-run-delta'],
    ['findings', `gardening-finding-row-${one.findingIds[0]}`, `gardening-finding-row-${two.findingIds[0]}`, 'gardening-finding-panel'],
    ['proposals', `gardening-proposal-row-${one.proposalId}`, `gardening-proposal-row-${two.proposalId}`, 'gardening-proposal-case'],
  ];
  const gardening = page.locator('app-gardening-page');
  for (const [name, kept, dropped, detail] of narrowedTabs) {
    await tab(name).click();
    await expect(page).toHaveURL(new RegExp(`/p/garden-one/gardening/${name}`));
    await expect(page.getByTestId(kept)).toBeVisible();
    if (dropped !== '') await expect(page.getByTestId(dropped)).toHaveCount(0);
    // Under a lens the project is the lens's, so neither a row nor the open record's header is marked or tinted.
    await page.getByTestId(kept).click();
    await expect(page.getByTestId(detail)).toBeVisible();
    await expect(page.getByTestId(kept).getByRole('img')).toHaveCount(0);
    await expect(page.getByTestId(kept)).not.toHaveClass(/tinted/);
    await expect(gardening.locator('fleet-kit-swatch')).toHaveCount(0);
    await expect(gardening.locator('.tinted')).toHaveCount(0);
  }

  // Under a lens the findings filters' options, and a chosen one's trigger, carry no swatch.
  await tab('findings').click();
  await page.getByTestId('gardening-findings-routine-filter').click();
  await expect(page.getByTestId('gardening-findings-routine-item-nightly')).toHaveCount(1);
  await expect(page.locator('.popup fleet-kit-swatch')).toHaveCount(0);
  await page.getByTestId('gardening-findings-routine-item-nightly').click();
  await expect(page.getByTestId('gardening-findings-routine-filter')).toContainText('nightly');
  await expect(page.getByTestId('gardening-findings-routine-filter').locator('fleet-kit-swatch')).toHaveCount(0);
  await expect(page.getByTestId('gardening-findings-routine-filter')).not.toHaveAccessibleName(/\(Garden One\)/);
  await page.getByTestId('gardening-findings-scope-filter').click();
  await expect(page.getByTestId('gardening-findings-scope-item-web')).toHaveCount(1);
  await expect(page.locator('.popup fleet-kit-swatch')).toHaveCount(0);
  await page.keyboard.press('Escape');

  expect(failures).toEqual([]);
});
