# Forges

See [settings resolution](./settings-resolution.md) for precedence and the tuning inventory.

A forge is the server that hosts a tenant's repositories and work items, such as github.com or a GitHub Enterprise host.
A hub holds each one as a stored record, managed with `blizzard hub forge`. A forge holds no credential: every
[repository](./repositories.md) and [work source](./work-sources.md) names the forge it lives on and a
[credential](./credentials.md) of its own on that forge.

```bash
blizzard hub forge create github --kind github --api-base https://api.github.com
blizzard hub forge list
blizzard hub forge get github
```

## Fields

| Field                       | Meaning                                                                                                                        |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `forge_id`                  | `frg_` followed by a ULID. It never changes, and every repository and work source stores it                                    |
| `slug`                      | The handle you type, named like a [repository's](./repositories.md#naming-a-repository). It may be edited                      |
| `name`                      | The display name, the slug when `create` is not given one                                                                      |
| `kind`                      | What the server is. Only `github` exists. It is set at creation and never changes                                              |
| `api_base`                  | The server's API origin, such as `https://api.github.com`                                                                      |
| `web_base`                  | The server's web origin, or null. When null the web origin derives from `api_base`; `web_origin` shows the result              |
| `rate_reserve_watching_pct` | Percent of the rate limit held back from watching callers ([account](#rate_reserve_watching_pct))                              |
| `rate_reserve_sweeping_pct` | Percent of the rate limit held back from sweeping callers ([account](#rate_reserve_sweeping_pct))                              |
| `attempt_timeout_seconds`   | The bound on each wait of a call attempt, or null for the default ([`attempt_timeout_seconds`](#attempt_timeout_seconds))      |
| `retry_delays_seconds`      | The waits before re-attempting an unavailable forge, or null for the default ([`retry_delays_seconds`](#retry_delays_seconds)) |

The kind decides which adapter speaks to the server and which operations a landing may rely on
([A missing capability](#a-missing-capability)).

Both addresses are stored as an origin in one canonical form: scheme and host lowercased, a default port and trailing
slashes dropped, the path kept as typed. An address with no `http` or `https` scheme, no host, whitespace, a user or
password, a query, or a fragment is refused `422`. Two spellings of one origin are one origin, so a tenant holds one
forge per server: a create or edit whose `api_base` another forge holds is refused `409 forge_origin_taken`, naming that
forge.

## `rate_reserve_watching_pct`

Default: unset (`null`), resolving to 20. This is the percent of the forge's rate limit held back from watching callers:
a watching call is sent only while more than this share remains ([the rate budget](#the-rate-budget)). Nothing in the
hub calls as watching today, so moving it turns no call away or lets none through; its one effect is the floor it puts
under the sweeping share. It takes 0 to 100, and the share in force for
[`rate_reserve_sweeping_pct`](#rate_reserve_sweeping_pct) must not be below it, an unset side reading its default: 50
here with sweeping unset is refused `422 rate_reserve_inverted`, naming both fields. An edit applies from the next call,
with no restart.

## `rate_reserve_sweeping_pct`

Default: unset (`null`), resolving to 40. This is the percent of the forge's rate limit held back from sweeping callers:
the work-source sweeps and the commit check are sent only while more than this share remains
([the rate budget](#the-rate-budget)). Raising it makes the sweeps wait sooner; lowering it lets them spend further
down. It takes 0 to 100 and must not be below the share in force for
[`rate_reserve_watching_pct`](#rate_reserve_watching_pct), an unset side reading its default, or the write is refused
`422 rate_reserve_inverted`, naming both fields. An edit applies from the next call, with no restart.

## Verbs

`create <slug>` stores the forge at revision 1. Every later change moves the revision by one:

- `edit <forge>` changes only the flags given: `--slug`, `--name`, `--api-base`, `--web-base`,
  `--rate-reserve-watching`, `--rate-reserve-sweeping`, `--attempt-timeout`, and `--retry-delays`.
  `--clear-rate-reserve-watching` and `--clear-rate-reserve-sweeping` each return one reserve to its default,
  `--clear-web-base` returns the web origin to the derived one, and `--clear attempt-timeout` and `--clear retry-delays`
  return each call-timing field to its default; a field given both a value and its clear is refused. `create` takes
  `--attempt-timeout` and `--retry-delays` too. `--attempt-timeout` takes seconds; `--retry-delays` takes
  comma-separated seconds (`1,3`), or `none` for no retry. `get` prints both, `default` for an unset one. A forge's kind
  cannot change: `edit` has no flag for it, a `PATCH` body has no field for it, and a configuration document entry whose
  `kind` differs from the stored forge's is refused `forge_kind_immutable`. An edit that leaves every field as it is
  writes nothing and keeps the revision. An edit of an address reaches every repository and work source that names the
  forge on its next use, with no restart.
- `retire <forge>` hides the forge from `list` unless `--include-retired` is given. A forge that an enabled repository
  or enabled work source names is refused `409 forge_in_use`, listing those records. A retired forge keeps its slug and
  API origin, so no other forge takes either.
- `enable <forge>` lifts the retirement. Enabling a repository or work source whose forge is retired is refused
  `422 forge_retired`, naming the forge, so enable the forge first.

`get`, `edit`, `retire` and `enable` take the forge's id or its slug. `get` lists the repositories and work sources that
name the forge. A renamed forge remains addressable by its former slug until another forge takes it, but a
[configuration document](./config-documents.md) must use the current slug. `edit`, `retire`, and `enable` take
`--if-match <revision>` and are refused, naming the current revision, when the forge has moved on. Every write is
recorded in the [change log](./config-changes.md).

Writes need the `config:edit` permission and reads need `fleet:view`. Over HTTP the verbs are `GET` and `POST`
`/api/forges`, `GET` and `PATCH` `/api/forges/{forge}`, and `POST /api/forges/{forge}/retire` and `/enable`, where
`{forge}` is an id or a slug. A create body carries `slug`, `kind` and `api_base`, with optional `name`, `web_base`,
`rate_reserve_watching_pct`, `rate_reserve_sweeping_pct`, `attempt_timeout_seconds`, and `retry_delays_seconds` (a JSON
array, `[]` for no retry); a `PATCH` applies only the fields present, and `null` clears `web_base`, a rate reserve, or a
call-timing field. A read carries the call-timing fields, `null` when unset. The forge's document schema is served at
`GET /api/config/schema/forges`.

## Doors

A forge is configured through the same doors as the records that name it:

- The CLI, as above.
- A [configuration document](./config-documents.md)'s `forges` section reconciled before the credentials, work sources
  and repositories that name its entries, so one file declares a forge and what lives on it. An apply never retires a
  forge and refuses an entry whose `kind` differs from the stored forge's.
- The board's Setup page ([who sees Setup](./board.md#who-sees-setup-and-settings)), whose Forges tab lists each forge
  with its revision, history, and the records that name it, and lets a user with `config:edit` create, edit, retire and
  enable one on a desktop. On a phone the tab is read-only and names the `blizzard hub forge` command that makes the
  change. A forge's detail shows its capabilities, its attempt timeout and retry delays (the default named as such), and
  each budget's last reading, or "no reading yet" before the forge has answered. Its create and edit forms take the
  attempt timeout in seconds and the retry delays as comma-separated seconds: blank keeps the default, and `none` means
  a single attempt with no retry. Beside it, the Credentials tab lists each credential with its forge, binding, and how
  many records name it, and lets a user with `config:edit` create, edit, retire and enable one on a desktop: the binding
  offers only those of the picked forge's kind, and a credential's detail shows its authority, read-only, the records
  naming it, and its history. On a phone the tab is read-only and names the `blizzard hub credential edit` command.

## Records that name a forge

A repository and a work source each name their forge by `forge`, an id or a slug, and are stored with its id. Reads
carry `forge_id`, `forge_slug`, and `forge_name`. A work source's forge must be of its provider's kind: another kind is
refused `422 forge_kind_mismatch`. An unknown or retired forge is refused `422 forge_unavailable`. A create that names
no `forge` is refused `422 forge_required`, and an edit cannot clear it.

A record no longer carries the forge's address: `forge_api_url` on a repository, and `api_base` or `web_base` on a work
source, are refused `422 field_moved_to_forge` at the field on every create and edit. The refusal names the forge that
now carries the field — the one the write names, else the record's own on an edit, else the tenant's forge holding the
origin sent — so set the origin on that forge instead ([upgrade.md](../upgrade.md#forges-replace-the-address-fields)).

The board links a commit's branch, and a landed repository's commit, through its project's linked repository record and
that record's forge, regardless of the chunk's work-item source. A landed commit's link from its pull request wins when
there is one. A missing or ambiguous repository match, or a chunk with no project, gives no link. The GitHub binding
derives both addresses from the forge's web origin, so a `web_base` edit moves the links of repositories that name it on
the next read; a forge kind without a browser-link binding gives no link.

[Checking forge addresses before the forge migration](./repositories.md#checking-forge-addresses-before-the-forge-migration)
owns the pre-flight check an upgrade runs first.

## The rate budget

The hub keeps one rate budget per forge and token authority — for a token held in a secret, the authority is
`secret/<name>`; for a GitHub App installation, `app/<app_id>/installation/<installation_id>`; and a source or
repository with no secret shares the forge's anonymous budget — in memory, shared by every caller that reaches the forge
under that key: every repository and work source acting as that token, a `deliver` step's landing, the commit check, and
each work source's forge-status labels, closes and fetches. Every write a `deliver` step sends as one token on one forge
goes out one at a time. The budget learns from the `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`
headers the forge answers with, and once its remaining falls it turns the least important callers away before a request
is sent, so each one waits for the reset rather than spending the last of the budget and failing:

| Caller                                                                  | Sent while the remaining is                                                        |
| ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| A landing (`land` and the step's other forge reads and writes)          | above none                                                                         |
| A watching caller (none today)                                          | above [`rate_reserve_watching_pct`](#rate_reserve_watching_pct)% of the limit (20) |
| The work-source sweeps — labels, closes, fetches — and the commit check | above [`rate_reserve_sweeping_pct`](#rate_reserve_sweeping_pct)% of the limit (40) |

A budget the forge has not answered yet, one answered without rate headers, one whose reset has passed, and every budget
after a hub restart send every caller. A forge that refuses a call for its rate — a `403` or `429` with nothing left, a
`Retry-After`, or a secondary limit — holds every caller of that key until the refusal lifts, a secondary limit for at
least a minute. A landing turned away answers `pending` and is polled again at the reset.

A work source's batch read goes out as one GraphQL request, which draws from the forge's `graphql` bucket rather than
its `core` one. It is admitted through the same gate, and the budget learns the bucket from the answer's
`X-RateLimit-Resource`. A GraphQL answer of `200` whose errors say `RATE_LIMITED` is a refusal like a `403` with nothing
left: it holds every caller of that key until the answer's `X-RateLimit-Reset`.

`blizzard hub forge get <forge>` prints each budget's last reading as a `budget` line — the secret, or `(anonymous)`,
the bucket, the remaining over the limit, and the reset — and `GET /api/forges/<forge>` answers the same as `budgets`,
each naming its `authority`. Nothing is listed before the forge has answered.

The hub records `forge-budget-low` (warning) when a budget's remaining first falls low enough to turn a caller away, and
`forge-rate-limited` (warning) when the forge first refuses one for its rate — each at most once per budget per reset
window, naming the forge, the authority, the secret, the bucket, the last remaining and limit, and the reset
([observability.md](./observability.md#the-operational-event-log)). A notice lost to a restart is not recorded.

## A missing capability

Each action the hub drives against a forge declares the operations it cannot do without, and each forge kind offers a
set of them. `land`, for one, reads refs, compares revisions, opens, updates and merges changes, and reads checks.
Before a `deliver` step's pass, the hub checks every resolved repository's forge against the action's list. A policy may
also need an operation only some work reveals, such as the branch operations a diverged fast-forward landing uses; the
hub checks those when it finds the need, before any unsupported mutation. A repository whose forge lacks one refuses the
visit: the hub records a `forge-capability-missing` event naming the capability, the repository, the forge, and the
credential the repository acts with, writes a `hub-log.forge-capability-missing` artifact, and escalates the chunk to a
person with cause `forge-capability-missing`. A step that needs a forge handle reveals credentials only for the
repositories that handle serves. Only an operator can change what a forge offers, so the remedy is a forge of a kind
that offers the capability, a token that can use it, or an action that does not ask for it.

An action can live without some operations, unlike the necessities above. `land` re-runs a failing check once only when
the forge offers it, and otherwise routes the failure as it would after one re-run.

## `attempt_timeout_seconds`

Default: unset (`null`), resolving to 30 seconds. It applies to the calls a repository's adapter sends to the forge, for
a `deliver` step's landing and for the commit check alike. It is not a bound on a whole attempt: connecting, sending,
each read of the answer, and waiting for a pooled connection are each held to it on their own, so an answer that keeps
arriving slowly can outlast it. Minting a GitHub App token within an attempt keeps its own 30-second bound. A wait that
runs past it fails the attempt as the forge being unavailable, and the call is retried after the forge's
[`retry_delays_seconds`](#retry_delays_seconds). Increasing it lets a slow forge answer; decreasing it gives up on a
stalled one sooner. It must be a finite number greater than 0.

Outer bounds still cap it. A hub node's action pass is cancelled at the node's
[`action_timeout_seconds`](./graph-node-keys.md#action_timeout_seconds), else `action_pass_seconds`, whatever its calls'
timeouts ([observability.md](./observability.md#the-operational-event-log)). The commit check stops waiting on the forge
after 10 seconds. A write holds the lock its token takes on the forge for each whole attempt, so a longer timeout keeps
the token's other writes waiting longer behind a stalled one. An edit reaches the forge's adapters on their next use,
with no restart.

## `retry_delays_seconds`

Default: unset (`null`), resolving to `[1.0, 3.0]`: a call to an unavailable forge is attempted again after 1 second,
then after 3 more. Each wait listed adds one more attempt, so the list sets how often and how patiently a call is
retried. An empty list (`[]`) makes one attempt with no retry, which is not the same as unset. A forge is unavailable
when it answers `5xx`, cannot be reached, or an attempt runs past the forge's
[`attempt_timeout_seconds`](#attempt_timeout_seconds); a refusal for its rate is never retried. It holds at most 5
waits, each a finite number of seconds, 0 or more.

The same outer bounds cap it: the waits count toward the action pass's bound and the commit check's 10 seconds. A write
releases its token's lock during each wait, never holding it through one. An edit reaches the forge's adapters on their
next use, with no restart.
