import { expect, type MockHub, type RunnerHost, runnerTest as test } from '../../harness/fixtures';

// A host checks each person signed in to its pages with the hub again. The mock hub mints the person's sign-in token and
// scripts the confirm route's answer (`sign_in_answer`); the controlled clock moves the host and the hub together, so the
// fifteen minutes pass without a wait. Every read is the host's public surface.
test.use({ clockMode: 'controlled', mockHubOfferIdp: true });

const PERSON = { sub: 'usr_alice', username: 'alice' };
const PAGE = '/api/host/environments';
const FIFTEEN_MINUTES = 15 * 60;

/** Signs `PERSON` in at `host` through its callback, as a browser posting the hub's form would; answers the cookie header. */
async function signIn(host: RunnerHost, mockHub: MockHub): Promise<string> {
  // The host signs in as itself once the hub has answered a report.
  expect((await host.stepHost()).outcome).toBe('completed');
  const login = await host.api.raw.get('/api/auth/login?return_to=/', { maxRedirects: 0 });
  expect([302, 307], JSON.stringify(login.body)).toContain(login.status);
  const client = new URL(login.headers.location!).searchParams.get('client')!;
  const state = /bz_runner_bounce_state_[^=]+=([^;]+)/.exec(login.headers['set-cookie'] ?? '')?.[1];
  expect(state).toBeDefined();
  const minted = await mockHub.seed.signInToken({ aud: client, ...PERSON });
  expect(minted.status).toBe(201);
  const callback = await host.api.raw.post('/api/auth/callback', {
    headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: `bz_runner_bounce_state_${client}=${state}` },
    data: `token=${minted.body.token}&state=${state}`,
    maxRedirects: 0,
  });
  expect(callback.status).toBe(303);
  const session = new RegExp(`bz_runner_session_${client}=([^;]+)`).exec(callback.headers['set-cookie'] ?? '')?.[1];
  expect(session).toBeDefined();
  return `bz_runner_session_${client}=${session}`;
}

test('test_a_person_who_loses_their_grant_is_out_of_the_pages_and_their_stream_within_fifteen_minutes', async ({ mockHub, runnerHost, runnerStream, clock }) => {
  const cookie = await signIn(runnerHost, mockHub);
  expect((await runnerHost.api.raw.get(PAGE, { headers: { cookie } })).status).toBe(200);
  const stream = await runnerStream(runnerHost.url, { headers: { cookie }, reconnect: false });

  await mockHub.levers.arm('sign_in_answer', { payload: { answer: 'sign_in_ended' } });
  await clock.advance(FIFTEEN_MINUTES);

  expect((await runnerHost.api.raw.get(PAGE, { headers: { cookie } })).status).toBe(401);
  // The stream judges its session again at its next keepalive and ends.
  await stream.waitForEnd({ timeout: 30_000 });
});

test('test_a_person_who_keeps_their_grant_works_past_fifteen_minutes', async ({ mockHub, runnerHost, clock }) => {
  const cookie = await signIn(runnerHost, mockHub);
  await clock.advance(FIFTEEN_MINUTES + 60);
  expect((await runnerHost.api.raw.get(PAGE, { headers: { cookie } })).status).toBe(200);
  const asked = (await mockHub.captured.read()).body.requests.filter((request) => request.path === '/api/fleet/sign-ins/confirm');
  expect(asked.length).toBeGreaterThan(0);
});
