import { expect, test } from '../../harness/fixtures';

// A person who keeps their grant works in a runner host's panel past the fifteen minutes after which the host checks
// them with the hub again: the check happens behind the page, so an edit typed but not yet saved survives, and the
// browser is never sent to the hub. A real hub and its stub IdP sign the hub's superuser in; the controlled clock moves
// the hub and the host together, so no wait stands in for the fifteen minutes.
test.use({ isolation: 'fresh-hub', runnerStarted: false, clockMode: 'controlled' });

const SUPERUSER = 'superuser@blizzard.test';
const TITLE = /Winter Fleet runner/;
const PAST_THE_RECHECK = 16 * 60;

test('test_a_person_who_keeps_their_grant_works_past_fifteen_minutes_with_an_unsaved_edit_intact', async ({ page, idp, runnerHost, clock, wideViewport }) => {
  test.setTimeout(180_000);
  await runnerHost.restart();
  await runnerHost.stop();
  await runnerHost.reconfigure({ public_url: runnerHost.url });
  await runnerHost.restart();
  await runnerHost.stepHost();
  await idp.profile(SUPERUSER);
  await page.setViewportSize(wideViewport);

  // Sign in once to learn the hub username, and name it the host's own superuser, who alone edits settings.
  await page.goto(`${runnerHost.url}/`);
  await expect(page).toHaveTitle(TITLE);
  const username = ((await (await page.request.get(`${runnerHost.url}/api/auth/session`)).json()) as { username: string }).username;
  await runnerHost.stop();
  await runnerHost.reconfigure({ auth: { superuser: username } });
  await runnerHost.restart();
  await runnerHost.stepHost();

  const runner = runnerHost.runners['runner-local']!;
  const p = `settings-${runner.id}`;
  await page.goto(`${runnerHost.url}/board`);
  await expect(page.getByTestId('identity-username')).toBeVisible();
  await page.getByTestId('nav-settings').click();
  await expect(page.getByTestId('settings-page')).toBeVisible();
  await page.getByTestId(`${p}-edit-throttle.budget.usd`).click();
  await page.getByTestId('setting-edit-value').fill('7.5');

  const navigations: string[] = [];
  page.on('framenavigated', (frame) => {
    if (frame === page.mainFrame()) navigations.push(frame.url());
  });
  const toTheHub: string[] = [];
  page.on('request', (request) => {
    if (!request.url().startsWith(runnerHost.url)) toTheHub.push(request.url());
  });

  const confirmations = (): number => runnerHost.log().split('\n').filter((line) => line.includes('"hub confirmed a sign-in"')).length;
  const before = confirmations();
  await clock.advance(PAST_THE_RECHECK);
  // The panel's next read of the host is served, and only because the host asked the hub again and it confirmed them.
  const served = await page.waitForResponse((response) => response.url().startsWith(`${runnerHost.url}/api/`) && response.request().method() === 'GET', { timeout: 60_000 });
  expect(served.status()).toBe(200);
  expect((await page.request.get(`${runnerHost.url}/api/host/environments`)).status()).toBe(200);
  await expect.poll(confirmations).toBeGreaterThan(before);

  await expect(page.getByTestId('setting-edit-value')).toHaveValue('7.5');
  await expect(page.getByTestId('identity-username')).toBeVisible();
  expect(navigations).toEqual([]);
  expect(toTheHub).toEqual([]);
});
