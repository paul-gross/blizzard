# Spend

An unattended fleet spends against the operator's harness billing with no ceiling by default; two optional caps live in
a `[runner.cost]` table under the runner's `[[runner]]` in `blizzard-host.toml`, absent by default — no table, no cap.
Every billed cost blizzard records derives from the harness's own reported figure, by subtraction and never by pricing:
blizzard keeps no pricing table of its own. Where a step's own reported figure is a subscription's literal zero, the
runner may still read OpenCode's own cached rates and label the result as an estimate ([Estimated cost](#estimated-cost)
below) — never fabricated, never guessed past what that cache says, and never presented as billed spend, though both
caps count it.

## The two readings of a reported figure

A harness is free to charge its figure against the whole session rather than the invocation that produced it. Claude
Code does exactly this on a resume, so its figure already contains every earlier turn of that session — and because a
session outlives the worker process running it, the figure reaches back across every worker the session was resumed
into. Each recorded fact therefore carries only its own share: the harness's figure minus everything the session had
already banked. Where an earlier invocation of that session recorded no cost at all, its dollars are not among what was
banked, so the next fact absorbs them along with its own: the session's total still lands right, while that one fact
reads high.

Which reading applies is settled per envelope, from the token count the harness says its figure covers, and never from a
version number. A version table would encode today's knowledge of a harness that updates itself underneath the runner,
and go stale silently — as wrong dollars, which is the one failure mode nothing else on the board would reveal. The
reading is whichever of two candidate counts the reported one sits nearer: the invocation's own tokens, or those plus
everything the session has banked. The candidates are separated by exactly what the session has banked, so the choice is
only as sharp as that separation is wide — and on a session's first invocation, with nothing banked, they coincide and
no decision is needed. An envelope reporting no such count is charged verbatim, its figure being that invocation's by
construction; one whose session total has gone meaningfully backwards — further than a rounding step — records no cost
at all, landing as PARTIAL rather than as a fabricated zero.

One shape cannot be separated: an invocation-scoped figure covering work the envelope's own token counts leave out — a
harness billing subagent turns it does not report. Because the reading is nearest-of-two, that hidden work only has to
reach **half** of everything the session has banked for the figure to be read as session-scoped; the subtraction that
follows then charges the invocation short, or, where it runs backwards, records no cost for it at all. Claude Code's
scope count does reach model work its per-invocation counts leave out, but its figure is session-scoped wherever that
happens, so the reading still lands right; an adapter that was invocation-scoped and billed uncounted work would not.

Nothing of this is visible while it goes right: a chunk's cost column and the fleet total simply read what the fleet
spent. A rejected figure shows as the PARTIAL `+` suffix, and the runner log carries one line naming the reported figure
that read below its session — the one place the two causes of an absent cost separate, a crashed worker being the other.
A session already running when a runner upgrades onto this reading keeps whatever its earlier facts banked: every
invocation from the upgrade forward is charged its own share, while the dollars those earlier rows recorded stay as they
were recorded, so that one session's lifetime total can read high until it ends.

## Usage models

The runner's local API exposes recorded invocation provenance at `GET /runners/{runner_id}/api/chunks/{chunk_id}/usage`.
The response is scoped to that runner's store and filtered to the named chunk; `items` are oldest first, with
`lease_id`, `kind` (`spawn`, `resume`, or `judge`), `harness_id`, `model`, node, epoch, generation, and recording time.
`limit` defaults to 50 and accepts 1–200; `offset` defaults to zero. An empty page means this runner has no recorded
invocations at that offset. The read does not expose transcript content or cost; use the chunk's spend view for
aggregate dollars and its transcript segment routes for individual turns.

Each runner usage fact names the model attributed to that invocation, including a separate fact for the judgement
resume; node and chunk totals include its cost. For Claude Code, the runner reads the actual model from the invocation's
assistant transcript records, the result envelope when it names a model, or an unambiguous single-model cost breakdown.
The reported model may differ from the session's expected model — the runner logs the mismatch rather than labeling the
observed spend with the expectation. When none of these sources identifies a model, the fact records `unknown` instead
of guessing from the session stamp or the runner's default. This attribution names an invocation, not every model whose
tokens a session-scoped cost figure covers
([The two readings of a reported figure](#the-two-readings-of-a-reported-figure) above).

A runner serves the facts one lease recorded at `GET /runners/<id>/api/leases/<lease_id>/usage`, oldest first, each with
its kind, spawn generation, model, token counts, and billed and estimated cost. A lease the runner never minted is
a 404.

## The two caps

Both caps trip on one figure: billed plus estimated spend, the same amount every surface renders
([Estimated cost](#estimated-cost) below).

`runner_ceiling_usd`, summed over a rolling window of `window_hours` (default 24, consulted only when the ceiling is
set), is checked each tick: crossing it engages the runner's local pause brake — the same brake `runner pause` sets:
spawn sites suppressed, no retries consumed, live workers left to finish — recording the ceiling and spend as the
pause's reason, the spend rendered as that figure —
`spend ceiling $60.00 reached over the trailing 24h (spend ~$61.37+)`. The ceiling raises no escalation — runner-scoped,
it has no one chunk to park. It does not auto-unpause when the rolling window later drops the spend back under it:
clearing the brake is always an explicit operator act — `winter runner start`, or the runner panel's Resume — exactly as
for a hand-issued pause. `GET /api/runners` and `winter hub status` surface the ceiling reason on a paused runner, and
`winter runner status` prints it on its brake line, so it reads differently from a manual pause.

`chunk_cap_usd` is checked between attempts, never by killing a live worker: when a chunk's total cost reaches it, the
runner parks the chunk `needs_human` at the next step boundary with an escalation whose cause is `spend-cap`, whose
detail names the cap and the spend rendered as that figure — `spend cap $5.00 reached (spend ~$5.20)` — and which
carries the usual takeover command. A capped chunk is not failed — no retry is consumed; resuming is human: raise or
clear the cap, then requeue.

## Usage limits

A harness can hit its own subscription's usage limit mid-turn, independently of either cap above — Claude Code and
OpenCode each report this in a recognizable shape (a synthetic rate-limit transcript record, an OpenCode 429 `error`
event), never inferred from cost or token figures. The runner classifies an exited worker generation or judge
elicitation against that shape and, on a match, marks the limit on the subscription it spends, with the harness, its
detail, and the reset the harness named; a runner that spends no subscription marks its own floor instead. A usage limit
engages no brake.

The limit belongs to the subscription. While the floor stands, runners spending it cannot start agents. They can still
claim eligible shell-only work and run shell checks, which spend no subscription quota. If an agent step follows a shell
step, the agent must wait for capacity. Runners on other subscriptions, or on none, keep working. Each hold has an
expected reset: the one the harness named, or, where it named none, the soonest pending reset of an exhausted window in
the first sample taken after the mark, and, until such a sample exists, the subscription's
[`assumed_reset_seconds`](./runner-settings.md#subscriptionassumed_reset_seconds) (default thirty minutes) after the
mark. A sampled window at 100% holds the floor the same way, so a subscription another host ran dry holds this host's
runners too.

A held runner says so to the hub: each registration reports the throttles saying no, so on its next registration the
board's runner row reads `waiting on <subscription> — exhausted, resets <time>` and `winter hub status` prints
`[declining: floor — <subscription> exhausted, resets <time>Z]`. A runner a brake holds shows its brake instead, and an
offline runner shows neither.

The floor opens on evidence that the held window has turned over, never on a reading merely under 100%: a fresh sample
showing it in a later period and under 100% opens it, before the expected reset as well as after, and a usage limit asks
the host for that sample early rather than waiting out the cadence
([External subscription usage](#external-subscription-usage) below). Where no sample can confirm — a provider binding no
sampler, or a runner naming no subscription — the floor opens at the expected reset. Where a sample should confirm and
none comes, the floor opens the subscription's
[`unconfirmed_grace_seconds`](./runner-settings.md#subscriptionunconfirmed_grace_seconds) (default one hour) after the
expected reset; a window sampled at 100% in its new period still holds. `winter runner clear-floor` opens it by hand
([control-verbs.md](./control-verbs.md)).

The limited lease is not failed and consumes no retry: it is parked in place, exactly like a per-chunk pause leaves a
chunk, and resumes on its own on the first tick its floor opens. With `on_usage_limit = "release"` in the runner's
`[runner.throttle]` table ([Throttles](#throttles) below), a parked lease whose floor still holds is let go instead: the
half-done step is abandoned, its spend kept on the runner's books, and the chunk goes back in the queue for whichever
runner's floor admits it, which starts the step over, with no retry used. A chunk an operator paused, or one waiting on
an answer, is never let go this way.

## Throttles

A runner can also be told when it may start work. Four throttles, each optional, are set in the runner's
`[runner.throttle]` table in `blizzard-host.toml`; a lever whose sub-table is absent does not exist, and a runner with
no effective throttles is held back by its subscription's floor alone, as before. A throttle absent from the file can
still exist in stored settings. File values seed the runner's settings; subsequent edits use the settings API or CLI and
take effect on a later tick ([runner settings](./runner-settings.md)).

```toml
[runner.throttle]
on_decline = "release"   # "hold" (the default) keeps a declined chunk waiting in its environment
on_usage_limit = "hold"  # "release" lets go of a lease a usage limit parks mid-step

[runner.throttle.pace]
window = "7d"        # a window label the subscription's samples report; its longest when absent
lead_pct = 5         # points spend may run ahead of the window's elapsed share

[[runner.throttle.pace.taper]]
from_pct = 90        # once 90% of the window is spent, spend may run only 1 point ahead
lead_pct = 1

[runner.throttle.utilization]
below_pct = 95       # work only while every named window is under this
windows = ["5h", "7d"]

[runner.throttle.budget]
usd = 40            # below the runner_ceiling_usd it stands beside
window_hours = 24    # the trailing window the spend is summed over; 24 when absent

[runner.throttle.schedule]
days = ["mon", "tue", "wed", "thu", "fri"]
hours = ["19:00-08:00"]
```

- **Pace** admits while the window's spent share is at most its elapsed share plus the lead. Five days into a seven-day
  window the elapsed share is 71, so a window 86 percent spent declines under the default lead of 5. Each taper step
  sets the lead from its `from_pct` of spend onward. The lead and each taper lead accept -100 to 100 points: `-5` holds
  spend at least five points behind elapsed, so even zero spend waits through the opening five percent of a new window.
  A hold that cannot clear before reset reports the reset time. A window the provider reports as null has nothing to
  pace, and admits. A window reported with no reset has not started, so nothing is spent in it: it admits and reads
  `<window>: not started`. With no window named, pace takes the longest running window, and admits on a not-started one
  only when none is running.
- **Utilization** admits while every named window, or every window the sample reports when none is named, is under
  `below_pct`. It waits for the soonest reset among the windows over the line. A named window the provider reports as
  null is a limit the plan does not impose: it stands under the line and reads `<window>: no limit`. Anthropic's top
  plan reports `five_hour: null`, so a `5h` line on that plan never holds. A window reported with no reset has not
  started and has nothing spent: it stands under the line and reads `<window>: not started`. A named window the sample
  does not carry at all still holds.
- **Budget** admits while the runner's spend over the trailing `window_hours` is under `usd`. The spend is the one
  figure every dollar line reads, billed plus estimated. It gives no `until`: the runner waits for its oldest spend to
  age out of the window, then carries on. Unlike the ceiling, which trips and stays tripped until a person clears it,
  the budget only holds back new starts, so a runner that spends through it on a long step still reaches the ceiling. A
  budget at or above `runner_ceiling_usd` summed over the same hours is invalid.
- **Schedule** admits while the host's own local time falls inside one of its spans. A span belongs to the day it starts
  on, so `19:00-08:00` on a Friday runs into Saturday morning. Spans are wall-clock times in the host's zone and follow
  daylight-saving changes; the `until` a runner prints is in UTC.

Pace and utilization judge the newest sample of the subscription the runner spends, so both need a subscription whose
provider is sampled. A sample is fresh for three of its subscription's sampling intervals, and a window whose reset has
passed is not read. A lever whose window is missing or whose sample is stale says no and names why, and says yes again
at the next fresh sample that carries it; it never falls back to an older sample or a guessed zero.

Before an agent start the runner asks, in order, the subscription floor, pace, utilization, budget, and schedule, and
starts only when each says yes. Shell checks bypass these model throttles. The gate is asked before a claim for agent
work and before each agent step, never inside one: a step already begun runs to its end, and a continuation of a parked
session answers to the floor alone. A chunk whose next step is declined waits between steps in its environment, with no
retry used, and enters the step once the throttles admit it. With `on_decline = "release"` it goes back in the queue
instead, cold, with no retry used: it waits `ready` at that step for whichever runner's throttles admit it, this one
included once they do. An agent step immediately following a shell visit waits in place even under `"release"` to
preserve edits in the held workspace. A runner whose brake is engaged, or a chunk an operator paused, always waits in
place. If the hub refuses the release, or is an older one without it, the runner keeps the chunk and waits as with
`"hold"`.

An invalid throttle halts that runner alone and names the key, for example `throttle.pace.taper[2].from_pct`, or
`throttle.on_decline` set to anything but `"hold"` or `"release"`; `winter-fleet runner host --check` reports it with
the rest. A `pace` or `utilization` table on a runner that spends no sampled subscription is invalid for the same
reason.

The runner's status shows each configured lever with its setting, answer, reading, and `until`, and its `on_decline` and
`on_usage_limit` choices ([control-verbs.md](./control-verbs.md)), and the runner panel shows the same. The hub learns
only which throttle is declining and its reading, never a setting: the board's runner row reads
`declining — pace: <reading>`, and `winter hub status` prints `[declining: pace — <reading>, until <time>Z]`.

## Partial totals

When a worker dies before the harness emits its final usage envelope, the attempt's tokens are recorded from the
transcript but its cost is genuinely unknown: an absent-cost row contributes its tokens and zero billed dollars. A row
flags its total PARTIAL (a trailing `+` on its figure, on the board and in `hub status`) only when it carries
**neither** a billed cost nor a reported estimate — see [Estimated cost](#estimated-cost) below; a row carrying only an
estimate is not a lower bound and does not flag PARTIAL. This is the one PARTIAL: the runner's two caps read it too, and
their escalation detail and pause reason carry the same `+`, so a crash-heavy chunk never silently reads cheap. A crash
is not the only way a row lands cost-absent: a reported figure that runs backwards against what its session already
banked records no cost either, for the reason
[The two readings of a reported figure](#the-two-readings-of-a-reported-figure) gives. A graceful restart no longer
produces a PARTIAL row on its own: the shutdown drain (see [Graceful restart](./recovery.md#graceful-restart)) waits out
each marked worker's own SIGINT-triggered envelope, so only a worker SIGKILLed at the drain's deadline, one that exits
on SIGINT without writing an envelope, or an outright crash still lands cost-absent.

`winter hub status` shows the per-chunk cost column, the fleet total, and a paused runner's ceiling reason;
[Estimated cost](#estimated-cost) below owns how an estimate folds into that same figure.

## Estimated cost

An OpenCode step billed against a subscription reports its cost as a literal zero, which the runner records as no billed
cost: when every step of an invocation reads that way, its `cost_usd` stays `None`, exactly like any other cost-absent
row. When that step's model has a priced entry in OpenCode's own local cache — `models.json`, refreshed by OpenCode
itself, keyed by provider and then by model — the runner estimates that one step's dollar cost from the cache instead,
pricing it the way OpenCode itself prices a step. Because OpenCode's rate can depend on a step's own prompt size, the
rate is always chosen from that one step's own tokens, never from an invocation's summed total, so two steps of the same
invocation can price at two different rates. A step whose model has no entry in the cache, or whose cache file is
missing or unreadable, stays cost-absent: never a raise, never a guess past what the cache says.

The runner reads the cache from `XDG_CACHE_HOME/opencode/models.json` when `[runner.worker] env_passthrough` passes
`XDG_CACHE_HOME` through to the worker, or from `HOME/.cache/opencode/models.json` otherwise — the default OpenCode
itself writes to. This is the same worker-owned environment mapping the worker's own identity is built from, never a
constant path, so relocating a fleet's OpenCode cache is a passthrough change, not a runner one. A worker running on
OpenCode's own configured default model — with no `provider/model` the runner ever resolved for it — still gets an
estimate: the process's own stdout events never name a step's provider or model, but when the chunk's own model is
unpinned and transcripts are wired, the runner reads that invocation's own transcript export, whose lines carry each
step's `providerID`/`modelID` regardless, and prices from the model it observes there. A chunk with a pinned model never
pays for that export read, since its own stamp already names what ran; with transcripts unwired, or an export naming no
model either, the step stays unestimated.

OpenCode 2 prices the same way from a different source: its own models catalog, a row in the SQLite store beside its
other state (`opencode/opencode.db`), not `models.json`. The runner opens that store read-only, so a running OpenCode
service keeps writing it, and reads the one model it needs. A step is priced at its own `provider/model` and its own
prompt size: the largest context override its prompt size reaches prices every token class of that step. An override
that depends on anything but context size (a service tier, a time of day, a date) is skipped, and the step prices at the
base rate. A model with no input or output price, or a cache write priced by retention window on a step that wrote cache
tokens, leaves the whole invocation's estimate absent, as an unknown model does. The store is found at
`XDG_DATA_HOME/opencode/opencode.db` when `[runner.worker] env_passthrough` passes `XDG_DATA_HOME` through to the
worker, or at `HOME/.local/share/opencode/opencode.db` otherwise. Only the catalog OpenCode keeps for its default models
URL is read: a catalog fetched from a custom `OPENCODE_MODELS_URL` is stored under a key blizzard does not read, so
those models stay cost-absent.

An OpenCode invocation's usage also counts the steps of every descendant session its `task` tool calls spawned — a
child, and that child's own children — read through `opencode export`, each step priced at its own message's model. The
runner also recovers root `task` parts still running when an invocation is interrupted, even when stdout stopped before
the task started. The invocation's recorded start and post-exit end bound the child's steps; a later judge starts a
separate window. A child continued across two invocations is counted once, through each invocation's own task window. A
child whose export cannot be read is logged and contributes nothing. The estimate is all-or-nothing across the root and
its descendants: one zero-cost step with no priced model leaves the whole invocation's `estimated_cost_usd` absent
rather than understated.

For an invocation that ends with a usage envelope, a billed step and a zero-cost, estimated step can both appear
together: its billed steps sum into `cost_usd`, and its estimated steps separately sum into `estimated_cost_usd` — the
two are never merged and never double counted. The transcript fallback (the crash/reap path) never bills — it always
records `cost_usd` as absent — and drops any estimate it would otherwise have built if it saw even one step with a real
cost, so that row still reads cost-absent and stays PARTIAL rather than surfacing a partial estimate. Separately from
all of that, the hub accepts and stores a reported `estimated_cost_usd` for a row: its own column, summed into its own
total, never folded into `cost_usd`. A chunk's or the fleet's billed cost is never inflated by an estimate, and an
estimate is never presented as billed spend.

Every surface — the CLI's `hub status`, `hub chunk list`, `hub chunk get`, and `hub analytics summary`, and every board
figure — renders a total as **one** amount, `cost_usd + estimated_cost_usd`, to the cent, carrying two independent
markers: a leading `~` whenever the total carries an estimate, meaning some part of the amount is estimated rather than
billed, and a trailing `+` whenever it is PARTIAL, meaning some row carried neither amount and the figure is a lower
bound. A total therefore reads `$4.00`, `~$4.05`, `$4.00+`, or `~$4.05+`, and a chunk whose cost is entirely estimated
reads `~$0.07` rather than a bare `$0.00`.

Every line reads the figure with its `~`: `runner_ceiling_usd` and `chunk_cap_usd` ([The two caps](#the-two-caps) above)
both compare that same amount, so a runner or chunk spending only subscription estimates still reaches its cap, and the
pause reason and escalation detail render the figure with the same markers.

## External subscription usage

A harness on a metered subscription tracks its own account's rate-limit window utilization independently of anything
blizzard spends or caps; the host samples it. `winter-fleet runner host` samples every `[[subscription]]` that
`blizzard-host.toml` declares, once per `sample_interval_seconds` (default 300 seconds when the key is absent), however
many of its runners spend that subscription — and a subscription no runner names is still sampled. Sampling runs on the
host's own thread, apart from every runner's tick, so a slow provider endpoint never holds a runner up;
`winter-fleet runner
tick` never samples. The usage-limit floor ([Usage limits](#usage-limits) above) and the pace and
utilization throttles ([Throttles](#throttles) below) judge by the sampled utilization; no cost cap consults it, and the
hub decides nothing by it.

Every sample crosses the wire carrying the `slug` of the subscription it belongs to, and the hub rejects one that does
not. A runner predating per-subscription reporting therefore needs upgrading before the hub that drops the singular
usage response — [`docs/upgrade.md`](../upgrade.md) owns that ordering.

Where the provider account can be identified, a sample also carries a one-way fingerprint of it, never the account ids
themselves. The hub shows it on every subscription's usage, and `GET /api/subscriptions` lists the tenant's
subscriptions with the hosts that report one fingerprint grouped as one plan. The grouping is for reading only: the
usage-limit floor and the throttles still act per host.

Two providers ship a sampler binding, selected by a declaration's `provider` key: `anthropic`, reading Claude Code's
OAuth plan, and `openai`, reading a ChatGPT plan's Codex usage. A provider naming neither stays declared and unsampled
rather than failing configuration, and no sample renders as an absent usage block on the board — never a fabricated
zero. The hub tracks every declared subscription's own sample independently, keyed on slug: one subscription going stale
or unsampled never blanks a sibling's. Both plans meter a 5h and a 7d window today, but only `anthropic` reads those two
as fixed: `openai` labels each window from the length its own response reports, so a plan metering differently is
rendered as it comes rather than forced into that pair.

Once a runner has declared its roster, the Fleet tab shows exactly one row per declared slug, whatever the age of its
sample — the roster, not sample age, now decides what shows. Each row carries its last good sample labelled with its
age, "refreshed &lt;age&gt; ago": styled normal up to fifteen minutes, amber past fifteen, red past an hour, and updated
live on the board's own clock tick rather than only on a fresh read. A slug that has never produced a sample reads "no
sample yet", naming its newest miss reason when one exists. Dropping a `[[subscription]]` block removes its row at the
runner's next registration, even though its stored samples and misses persist. A runner that predates the roster (an
older client, or one declaring none) keeps the prior behavior: its rows show only while sampled within the last fifteen
minutes, the sole staleness gate that survives for it.

Each binding reads the credential file its own vendor CLI writes: `~/.claude/.credentials.json` for `anthropic`,
`~/.codex/auth.json` for `openai`, either overridable per declaration with `credentials_path`. **Blizzard never writes
that file** — the vendor CLI owns the refresh flow, its lock, and its refresh-token rotation — but renewal is delegated
to it, per provider. `openai` carries a renewal binding: once the access token is within ten minutes of its own expiry,
the runner asks `codex app-server` for a proactive refresh, at most once per the subscription's own sampling interval,
so an idle runner keeps sampling without anyone running `codex` by hand. Renewal runs on its own schedule inside
`winter-fleet runner host`, apart from sampling, so a slow or hung `codex` never holds up the runner's other work; a
sample taken just before a renewal lands can still miss as `credential_lapsed`, and the next sample after it succeeds.
`winter-fleet runner tick` never renews. The runner records each renewal attempt before asking `codex`, so a renewal
whose outcome is lost, to a crash or a failed write, is never repeated within that interval. It needs the `codex` binary
reachable from the runner's environment; a renewal that times out or is refused is recorded as a failed outcome with its
reason, never a raise. `anthropic` binds a renewer too: within 4 minutes of expiry it runs a minimal headless `claude`
one-shot (haiku, one turn, no tools, MCP servers, settings or session) and counts the renewal done once `expiresAt` in
`~/.claude/.credentials.json` has moved forward — even if the call itself was throttled, since Claude Code refreshes
before it sends. It needs the `claude` binary reachable from the runner's environment. An expired refresh token still
needs an operator login and shows the lapsed condition below.

Each binding samples its vendor's public usage endpoint — `https://api.anthropic.com` or
`https://chatgpt.com/backend-api` — unless the declaration sets `usage_api_base` to another `http(s)` base, such as a
provider gateway. The adapter keeps its own usage path, headers, and failure behavior under it. A value that is not an
`http(s)` URL with a host, or that carries credentials, a query, or a fragment, fails config load.

A sample that produces nothing carries one of four reasons: `credential_lapsed` (a token past its own expiry, or a 401
from the provider), `credential_unreadable` (a missing or unparseable credential file), `endpoint_unreachable` (a
connection failure, a timeout, or any other non-2xx status), and `response_unparseable` (a body the binding could not
read). Every reason surfaces on the host: `winter runner status`, the subscriptions atop the panel's host page — which
also show each subscription's newest usage windows and when they were sampled — and `GET /api/host/subscriptions` (each
subscription naming the runners that spend it) show the newest attempt's outcome and its miss reason, and beside it the
newest renewal: when it was attempted, and whether it renewed, failed (with its reason: vendor CLI unavailable, timed
out, vendor refused, or an unreadable vendor response), or has no outcome recorded. The probe below prints the miss
reason in operator words. Every miss crosses to the hub the same way a sample does — reporting
`{slug, name, missed_at, reason}`, never a token, a refresh token, or a path — but only `credential_lapsed` renders: a
slug whose newest lapsed miss postdates its newest sample shows on the board as "credential lapsed — log in again on
this runner" in place of its pace bars. Its refreshed-age label and tier still render alongside the notice — they
describe the last good sample, not the lapse — and once a runner has declared its roster the notice carries no age gate
of its own: it stays until a fresh sample or a different miss reason supersedes it, rather than ageing out. A reason
this hub does not recognize, as from a newer runner, supersedes it too, and its row names no reason. Any other reason
leaves the row reading "no sample yet" with that reason named, exactly as a never-sampled slug's, even though the hub
has stored it.

Credentials never leave the runner machine: the sample reads the runner's own local OAuth credential file, and only
derived utilization percentages, window labels, and reset times cross the wire to the hub — the bearer token is never
reported, stored, or forwarded.

Declaring any `[[subscription]]` turns the legacy table off entirely, so a runner adding a second plan must declare both
— and keep the Anthropic one on the slug `anthropic`, the join key its existing hub-side samples are stored under. "Off
entirely" includes the legacy table's own `credentials_path` and `sample_interval_seconds`: a runner that had customized
either must restate it on the Anthropic declaration, or it silently reverts to the default path and 300 seconds.

```toml
[[subscription]]
slug = "anthropic"          # keep this slug: renaming it orphans the stored history
name = "Anthropic"
provider = "anthropic"

[[subscription]]
slug = "openai"
name = "OpenAI"
provider = "openai"
sample_interval_seconds = 300
```

`winter-fleet runner external-usage probe <slug>` samples one subscription the host declares, by its slug, once and
prints the parsed snapshot without writing, ticking, or reporting to the hub — confirming that subscription's
credentials and cadence without waiting on a scheduled sample. It is also where the two silent outcomes separate: a
declaration whose `provider` names no binding — a typo, most often — prints that it has no sampler, where a
declared-and-bound subscription that got nothing back prints its miss reason instead — `credential lapsed: log in again`
for a token past its expiry. A runner with no `[[subscription]]` declared has exactly one slug to name: `anthropic`, the
legacy table's own subscription.
