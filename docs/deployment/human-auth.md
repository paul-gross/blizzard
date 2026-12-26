# Human authentication

Human authentication puts an operator's login to the hub's own web/API surface behind SSO — distinct from runner
authentication ([runner-auth.md](./runner-auth.md)), the machine identity plane.

## Enabling SSO on the hub

The hub's `[auth]` table in `winter-hub.toml`, scaffolded by `hub init`, is the rollout knob: `mode = "none"` (the
shipped default) resolves every request to the implicit operator/superuser identity with no store read, so a fresh or
upgraded hub works unauthenticated until an operator opts in. `mode = "oauth"` activates the session/permission seam and
requires at least one `[[auth.oauth.provider]]` entry; a provider's `type` selects `"github"` (an OAuth App) or `"oidc"`
(a generic issuer discovered via `<issuer>/.well-known/openid-configuration`), and the scaffold's commented provider
block is the field-by-field reference.

A provider's `client_secret_env` names an environment variable, never the secret itself; the secret is a deployment
credential in the hub's runtime env file.

A sign-in's email counts only when its provider vouches for the address. A `github` provider always does: GitHub reports
an address as verified only once its owner has proven it. An `oidc` provider does only when its entry sets
`emails_authoritative = true` (default `false`). Only an address the provider vouches for accepts an invitation or
claims `[auth].superuser` — any address it reports as verified on the account. Only the account's primary address, when
vouched for, links a first sign-in to the existing account holding exactly that address — the email merge that lets one
person sign in through a second provider and land on the same account. A provider that is not authoritative therefore
signs in only identities already linked to a user. Any other sign-in through it writes nothing and is refused: as
`invite_only`, or, when it was started from an invitation link, as `invitation_email_mismatch`, and that invitation
stays live ([Who may sign in](#who-may-sign-in)). Set the key only for a directory you trust for every address it
reports as verified — one that lets its users claim an address they do not own would let them accept an invitation meant
for someone else, sign in as another person's account, or claim the superuser. The key is refused on a `github` entry
and must be a boolean.

`winter hub rotate-signing-key` mints a fresh current IdP signing key, demoting the old to previous; runners re-fetch
JWKS on an unknown `kid`, no restart needed; under oauth the verb takes `hub-admin:grant`, a hub administrator's
permission, and needs a logged-in session.

## Who may sign in

Sign-in is invite-only. A sign-in is admitted when one of these holds, and refused otherwise, writing nothing:

- **A known identity.** The provider identity is already linked to a person's account.
- **A known email.** The account's primary address, vouched for by an authoritative provider, belongs to an existing
  person: the email merge above links the identity to that account.
- **An invitation.** The sign-in was started from an invitation link, and an address the provider vouches for matches
  the invited one, ignoring case. The person joins the invitation's tenant with its role
  ([tenants.md](./tenants.md#invitations) owns issuing one).
- **The configured superuser.** An address the provider vouches for is the `[auth].superuser` nobody has claimed yet;
  that person needs no invitation ([Roles](#roles)).

A known person who belongs to no tenant still signs in, and the board shows them only *You don't have access to anything
here yet. Reach out to your administrator for access.*

A refused sign-in lands on the board's login page as `/login?refusal=<code>`, and the page shows the text for the code:

| Code                        | When                                                                                                                                           | The page says                                                                                                                  |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `invite_only`               | A sign-in by a person the hub does not know, with no invitation                                                                                | *You don't have access to anything here yet. Reach out to your administrator for access.*                                      |
| `invitation_unusable`       | The invitation is expired, revoked or already used, or its tenant was deleted                                                                  | *This invitation is no longer valid. Reach out to your administrator for a new one.*                                           |
| `invitation_email_mismatch` | No address the provider vouches for matches the invited one, or the provider is not authoritative for its addresses; the invitation stays live | *This invitation is for a different email address. Sign in with the account that uses it, or reach out to your administrator.* |

An unknown code shows the `invite_only` text. A person already signed in who opens an invitation link goes through the
same check, with the same codes.

## CLI sessions

`winter hub login` opens a browser to the hub's own authorize endpoint (PKCE, an ephemeral 127.0.0.1 loopback redirect)
so login completes at the hub, storing the session token locally; `--paste` swaps in a paste-code fallback for a
headless or remote shell with no reachable loopback listener. `winter hub logout` deletes the local session and revokes
it at the hub, so a leaked token stops resolving. The revocation also ends every event stream (`GET /api/events/stream`)
opened under that session, in every tenant; the same person's other sessions keep streaming, and a reconnect with the
revoked session is refused with `401`.

Changing or revoking a person's role in a tenant ends their streams there, under every session, and nobody else's. A
client that reconnects gets what the person may now see.

## Roles

A person's role is per tenant: a membership of `guest`, `contributor` or `admin` in each tenant they belong to.
[tenants.md](./tenants.md#members-and-roles) owns the roles, a tenant's members, and invitations. A person who belongs
to no tenant holds nothing beyond the public self routes (`GET /api/me`, login, logout) — no board read, no writes.
guest reads the tenant's fleet and mutates nothing; reading a chunk's stored transcript segments takes
`transcript:read`, held at contributor and above, since a transcript carries everything a worker saw.

A tenant's admin changes its members' roles with `winter hub member grant <user_id> <role>`
(`PUT /api/members/{user_id}`, gated on `user:manage`), or on the board's Settings → Members page, listed only for a
caller holding `user:manage` on a hub with a login configured. Nobody changes their own role, and the tenant's last
admin keeps theirs. Above every tenant, a hub administrator holds the four hub-level permissions
([tenants.md](./tenants.md#hub-administrators)).

`[auth].superuser` names one email as the bootstrap identity, ensured at every hub boot: the first sign-in whose
provider vouches for that exact address, as the account's primary or another verified address, claims it and becomes a
hub administrator, whether it signs in a new person or an existing one. An account merely holding the address never
claims, nor does a sign-in through a provider that is not authoritative. Until claimed, the intent sits pre-provisioned,
surfaced in the boot log and an `auth_facts` entry on every restart. Changing `superuser` to a different email records a
new intent, claimed the same way, and the previous claimant stays a hub administrator; unsetting it cancels an intent
nobody has claimed. Configuration never revokes anyone.

### Transcript surfaces

The chunk board page's Transcripts tab is gated on `transcript:read`: without it the tab option is hidden, and a held
deep link renders a permission notice rather than a generic error. `transcript:read` also gates the Node history tab's
per-step Transcript accordion; that tab option is never hidden (a step's artifacts still show) — the accordion renders
an in-place no-permission notice off the same backend 403.

The runner's machine panel serves the same chunk route; its Node history wires no per-step transcript because the hub's
transcript routes structurally reject a runner-authenticated bearer, and its own Transcripts tab reads the runner's own
shipped segments via its bearer token instead ([runner-auth.md](./runner-auth.md),
[runner-doors.md](./runner-doors.md)). A runner reading back its own shipped segments sits outside the role ladder
entirely, gated on its runner bearer token ([runner-auth.md](./runner-auth.md)).

## Federating a runner's web surface

A runner wanting its human web surface reachable via the hub's SSO bounce declares `public_url` in the top level of
`winter-host.toml` — the browser-reachable base URL(s) it answers on, deriving the redirect URIs
(`<public_url>/api/auth/callback` each) it presents to the hub. `public_url` empty (the scaffold default) registers no
federation identity, leaving the runner's human surface unreachable via SSO — also the correct state when the hub runs
mode `"none"`, since there is no IdP to bounce to.

`public_url` takes one URL or a list; more than one matters because the browser, not the runner, POSTs the federation
token to the redirect URI, which therefore resolves in the browsing device's own network namespace. Every declared
origin registers with the hub, which exact-matches presented redirect URIs against the set; the runner selects among
declared origins per request by the arriving Host. A browser whose Host matches none — `localhost` against a declared
`127.0.0.1` — is first redirected to the same login on the first declared origin, the canonical one the hub records as
the runner's URL, so the bounce cookies are set where the callback will land. Selection is membership in the declared
set, never construction from the request: a forged or unrecognized Host resolves only to a declared origin, never
reflected into a redirect URI. That redirect is a single hop — a Host still matching nothing after it, as behind a proxy
that rewrites Host, falls back to presenting the canonical callback, which completes only if that proxy fronts the
canonical origin, and sends the browser to its own machine for a loopback canonical. The runner logs a warning naming
the arriving Host and the declared set both when it redirects and when it falls back — the signal to check the origin
the browser used, or the proxy.

Each `public_url` entry must equal the origin the browser shows exactly — scheme, host, and port — because selection
compares it against the request's Host; a proxy terminating TLS on 443 makes the visible origin
`https://runner.example`, which a declared `https://runner.example:8431` never matches, so every sign-in is redirected
off the proxy to `https://runner.example:8431` — reachable or not — and the hub raises nothing; only the runner's
warning names the mismatch. `localhost` and `127.0.0.1` are distinct origins to browser and guard alike, so the
undeclared one signs in only by being redirected to the canonical origin. Two entries a browser cannot distinguish —
differing only in scheme or in an explicit-versus-default port — are refused at config load. A non-URL `public_url`
value, an entry carrying a path, userinfo, or a non-numeric port, and two entries naming one browser origin all fail at
config load rather than surfacing later as an opaque unregistered-redirect_uri refusal.

The board links a host's first declared origin that answers as that host, by probing each origin's `GET /api/health`
from the browser. The runner admits that cross-origin read from its `hub_url` origin only, so `hub_url` must be the hub
origin the browser shows the board on — a `hub_url` naming a different spelling of the hub (an internal address, say)
leaves every origin unverified and the board shows the host as unreachable.

Registration happens on the runner's reconciliation tick: a widened set reaches the hub on the first tick after a
restart, and a login attempted before that tick is refused as an unregistered redirect URI.

Only two origin classes complete a bounce: loopback at either scheme, and non-loopback only as https — on non-loopback
plain http the bounce cookies cannot be Secure, browsers refuse `SameSite=None` without Secure, and the cross-site
callback arrives cookie-less, failing every time. A loopback origin is exempt: browsers treat loopback as potentially
trustworthy at any scheme, which is why a 127.0.0.1 runner federates against a hosted hub with no proxy configuration.

For a runner whose `public_url` declares a proxied https origin, `trusted_proxies` is a hard requirement, not a
refinement: the federation token returns by cross-site `form_post` and needs `SameSite=None` bounce cookies, which
browsers honor only alongside Secure — a scheme read as http drops them to Lax, the browser withholds them on the
cross-site POST, and the callback fails its state check, surfacing as "bad or expired state".

### Who may sign in to a runner

The hub signs a person in to a runner, or to a host, only when they hold `fleet:view` across the runner's tenant — a
tenant-wide grant whose role carries it. Anyone else gets the same undifferentiated 400 `unknown client` as an unknown
runner id or an unregistered redirect URI: a person with no membership in the tenant, and equally a member whose grants
cover only some projects. A project-only member who sees that 400 needs a tenant-wide grant, not a fix to the runner.

The token the hub mints carries the person's `role` and `verbs`. `verbs` lists the verbs they hold across the tenant,
sorted. `role` always names a built-in role — `guest`, `contributor` or `admin` — and reads `guest` for a role the
tenant defined, so a runner that reads only `role` still signs the person in. The runner's own `[auth]` policy still
comes first (see [Runner-local roles](#runner-local-roles)).

A runner or host can ask the hub later, with its own credential, whether a person may still be signed in there:
`POST /api/fleet/sign-ins/confirm` with `{"user_id": ...}` answers `200` with their username, role and current verbs, or
`403` `sign-in-ended` for anyone the hub would no longer sign in. A refused credential gets `401`, or a `403` naming the
retired runner or host, never `sign-in-ended`.

### Checking a signed-in person again

A runner's session keeps the person's hub id, and the host asks the hub about each person again while the session lasts,
behind the page; nothing reloads it. A sign-in counts as a confirmation, and the host's store keeps each person's last
confirmation and refusal, so a restart forgets neither. By the time since the last confirmation:

- under 10 minutes, the session is served;
- from 10 to 15 minutes, it is served and the hub is asked meanwhile, once however many requests come;
- from 15 minutes, or with nothing recorded, the hub is asked first.

A `200` replaces the verbs held, at once. `sign-in-ended` ends every session the person began before it, for good: their
old cookie stays refused even once they are granted again, and a new sign-in works. A refused runner or host credential
ends every session on the host, with no grace. A hub without the route (`404`) leaves sessions as they were. The
runner's own `[auth]` policy still comes before the token's verbs and every answer (see
[Runner-local roles](#runner-local-roles)).

So a lost grant is felt within 15 minutes while the hub answers, up to an hour after the last confirmation while it
cannot be reached, and at its expiry for a session minted before this check, which keeps no hub id. A live stream is
judged by the same rules while open, and ends when its session does.

### While the hub cannot answer

After each start a runner asks its hub whether it has sign-in, on the first request that needs to know. Until the hub
answers, the runner treats sign-in as on: over the network its API answers `401` and its pages redirect to sign-in,
except to a session that still verifies. Only the hub's own answer opens them: a timeout, an error or a proxy's `404`
page does not. The runner asks again on a later request, at most every 30 seconds, and needs no restart once the hub is
back. So a runner whose hub runs mode `"none"` is closed over the network after a start until that hub has answered
once. The `winter runner` commands that use the runner's Unix socket work throughout.

A session that still verifies is served only while its person was confirmed within the hour — except a session minted
before this check (it keeps no hub id), one on a host whose hub predates the route (`404`), and one on a host with no
credential to ask with, each served as issued until it expires. When the hub does not answer a check, the last verbs
serve until one hour after the last confirmation; after that the page answers `503`, saying the hub cannot be reached to
confirm the sign-in, until the hub answers. An unanswered check is not repeated for 30 seconds for anyone on the host,
and while the outage lasts later checks go out behind the page, so it holds up only the requests waiting on its first
check. The runner also repeats the check every 30 seconds by itself, whether or not anyone is using its pages. The
outage ends once the hub is seen answering — a check, a sign-in, or the host's own report — after which the next request
that is due asks first again. A person with no recorded confirmation is not served without an answer.

### Keeping sessions across a runner restart

The runner's session cookie is signed with a secret read from the environment variable `session_secret_env` names in
`winter-host.toml` (default `WR_SESSION_SECRET`); the toml holds only the name. Generate a value with
`openssl rand -base64 48` and set it in the runner process's environment — for the packaged unit, its `EnvironmentFile`
(`/etc/blizzard/runner.env`). The runtime dir's `.env` won't do: the daemon reads only hub tokens from there, to import
into its store. It must be base64 decoding to at least 32 bytes, or config load fails with a `ConfigError` naming the
variable. With the secret set, a session minted before a restart still verifies after it, until it expires —
[`auth.session_seconds`](./runner-settings.md#authsession_seconds) after sign-in, 8 hours by default; unset or empty,
the runner draws a fresh secret each start, logs that sessions will not survive a restart, and every board logs in
again.

Each runner needs its own secret. A secret shared across runners lets a session minted on one verify on another and
carry a role resolved under the first runner's config.

## A host as a sign-in client

A runner host serves one panel for every runner it runs, so it signs the operator in once, as its own client.
`authorize` accepts a host id as `client`, exact-matches `redirect_uri` against the `redirect_uris` the host reported,
and mints a token whose audience is the host id, on the same terms as a runner's (see
[Who may sign in to a runner](#who-may-sign-in-to-a-runner)). A runner with no host keeps signing in as its own client.

A host that holds a host token — a registered host ([runner-auth.md](./runner-auth.md)) — signs in as its host id: the
`client` it presents, the audience it requires of the token, and the name of its session cookie,
`bz_runner_session_<host id>`. One sign-in then reaches every runner's pages under the panel. The host is the client
only while its latest report was answered with the identity it recorded. Before its first answer and while the hub is
unreachable, `login` answers 503, but sessions are still read under the recorded identity and checked as in
[While the hub cannot answer](#while-the-hub-cannot-answer). While the hub refuses its token, answers as another host or
tenant, refuses its version, or predates hosts, the panel offers no sign-in and reads no session. Its runners keep
working meanwhile, and sign-in returns at the next answered report, with any session still inside its TTL. A host with
no host token keeps signing in as its first runner, as before.

A registered host signs in as itself with every runner halted too, on the same conditions.

An unknown host id, a callback the host has not reported, and a person without `fleet:view` across the host's tenant all
get the one undifferentiated 400 a runner client gets. Only a person holding `fleet:view` across the tenant who presents
a reported callback can tell a retired host apart, by a 403.

## Runner-local roles

Runner-local role resolution is a separate `[auth]` table living only on the runner, never in the hub store or its admin
page. `hub_role_default` is the fallback runner-local role for a hub identity with no override: `"mirror"` (the default)
trusts the hub's own role claim verbatim, while a fixed cap (`"contributor"`/`"guest"`/`"pending"`) floors every
unmatched identity regardless of hub role. `[auth.users]` overrides that default per hub username, resolved from the
JWT's username claim only — never email, which is mutable and may be null.

The runner's `[auth].superuser` names a hub username as this runner's own sovereign — config-only, never assignable
through a JWT claim, mirroring the hub's bootstrap identity.

## Behind a reverse proxy

Behind a TLS-terminating reverse proxy two connection-derived decisions go wrong: the daemon sees plain http from the
proxy, minting the session cookie without Secure even on an end-to-end HTTPS deployment, and every request arrives from
the proxy's own IP, collapsing all clients into one login-throttle and `auth_facts`-actor bucket; both are correct on
direct exposure.

`trusted_proxies` — a top-level key in both `winter-hub.toml` and `winter-host.toml` — lists proxy addresses or CIDRs
whose forwarded headers are trusted; when and only when the direct peer matches, `X-Forwarded-Proto` decides the
effective scheme (the cookie Secure flag, on both daemons) and the rightmost untrusted hop of `X-Forwarded-For` becomes
the throttle and fact client IP. An unlisted peer keeps its direct-connection values whatever headers it carries, so a
direct client cannot forge its scheme or spoof `X-Forwarded-For`; empty (the default) ignores both headers from every
peer. Only `X-Forwarded-*` headers are honored — RFC 7239 `Forwarded` and proxy-protocol framing are not consulted, and
no `X-Forwarded-Host` is read, so a rewritten Host cannot be recovered.

`[auth.login_throttle]` tunes the login throttle that bucket feeds; change its keys live through
[hub settings](./hub-settings.md), while `trusted_proxies` still decides what a client address is. `capacity` (default
`10`) is the tokens per client address and `refill_seconds` (default `6`) the seconds per token refilled; a sign-in
spends two. `enabled = false` admits every sign-in unthrottled (the hub logs `sign-ins are unthrottled` at boot if
disabled then). Lift the throttle only on a hub whose every sign-in is the operator's own, or a test hub.

The proxy must set `X-Forwarded-Proto` and `X-Forwarded-For`, and in front of a runner must also pass the browser's
original Host through unchanged, since per-origin callback selection reads that header and nothing else; nginx replaces
Host by default, so set `proxy_set_header Host $host` explicitly. Caddy's `reverse_proxy` and `tailscale serve` set all
three headers automatically.

An nginx proxy in front of the hub also needs `client_max_body_size` raised for the transcript lane: a shipped record
may reach the hub's per-record cap (10 MB by default, settable) while nginx's own default of 1 MB 413s such a record
before the hub adjudicates it; raise it whenever `record_max_bytes` rises — Caddy has no equivalent default limit.
