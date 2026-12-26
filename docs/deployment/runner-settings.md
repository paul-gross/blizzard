# Runner settings

See [settings resolution](./settings-resolution.md) for precedence and the tuning inventory.

Each identified runner has its own settings record in the runner store, and the host has one more for its own live keys.
On every start, explicitly authored live settings in the host file seed keys that have no stored entry. Thus a key newly
added to the file can be seeded on a later start; omitted keys resolve to defaults. Existing entries, including an
explicit unset, are not overwritten by later file edits or restarts. Use the settings API or CLI to change stored
settings. Boot-only settings — the host's, such as the hub address and authentication, and each runner's — remain
file-owned and require a restart. Runner identity is immutable.

## The host's settings

The host's record holds its top-level live keys: `tick_seconds`, `auth.session_seconds`, `hub_timeout_seconds`,
`shutdown_drain_seconds`, `transcripts.ship`, `transcripts.record_max_bytes`, `transcripts.chunk_max_bytes`,
`worker_stdout.retention_days`, `tracing.sweep_seconds`, `tracing.settle_seconds`, `tracing.batch_limit`,
`tracing.max_lag_seconds`, `tracing.replay_max_window`, `tracing.worker_programs`, `tracing.worker_program_services`,
`tracing.harness_telemetry`, `workers.hung_after_seconds`, `workers.no_progress_after_seconds`,
`retention.outbound_days`, `retention.heartbeat_days`, `retention.execution_observation_days`,
`retention.usage_sample_days`, `retention.credential_renewal_days`, `tools.path_prepend` and `tools.env_passthrough`. A
table value such as `tracing.worker_program_services` is one whole entry. Each key's lifetime is in the settings view: a
`pass` key reaches the next runner tick, host pass, trace sweep or sign-in, and a `session` key — the `tools.*` keys and
the three worker tracing keys — reaches the next worker spawn, tool child or worker export, never one already running.

The host seeds its record at start, before any runner is built, in one write. Beyond the file's authored keys, without a
`[tools]` table, the seed captures the profile every runner declares alike as the `tools.*` entries, when that profile
is not empty. Once the store holds a `tools.*` entry, the host no longer refuses runners whose file profiles disagree,
and later file edits to the runners' worker values do not move the host's profile. See
[worker environments](./worker-spawn.md) for the two profiles. Worker sessions use the stored runner settings.

A write that moves `tick_seconds` or `tracing.sweep_seconds` wakes every timed driver to re-read its interval: one whose
new due time, counted from the end of its last pass, has passed runs at once, and the others wait out the rest. A cut
from an hour to a second therefore takes hold without waiting the hour.

## Lifetimes and status

A pass holds one coherent snapshot: a change made during a tick applies on a later tick, not halfway through the current
one. New invocations use their launch settings; already running work retains its own settings and harness set. Changing
a setting that selects a harness configuration bundle can rebuild the set. For a published bundle, its source is
fingerprinted each pass, so an in-place content change can also trigger a rebuild without a restart. A failed live
rebuild leaves the last good context in use and is retried.

The settings view reports the record `revision`, each key's resolved `value`, `source` (`entry` or `default`),
`lifetime`, and available write provenance. `in_force.revision` and `since` identify the snapshot actually in use;
`in_force.failed` identifies a failed revision, error and time. A newer stored revision does not by itself mean a pass
has applied it. Older lease spawns can have no recorded launch revision. If the settings cannot be resolved, `settings`
is empty and `settings_error` explains why; the record revision and `in_force` status remain available. No resolved
values are substituted from an older revision.

## Operate

Select a runner by id or name with `--runner` when the host has more than one. The CLI reaches the running daemon via
its runtime directory or `--runner-url` and prints JSON:

```bash
winter runner settings get --dir /var/lib/blizzard --runner <id>
winter runner settings get agents --dir /var/lib/blizzard --runner <id>
winter runner settings set agents 2 --dir /var/lib/blizzard --runner <id>
winter runner settings set throttle.budget.usd 25.0 --dir /var/lib/blizzard --runner <id>
winter runner settings unset runner_prompt --dir /var/lib/blizzard --runner <id>
winter runner settings changes --dir /var/lib/blizzard --runner <id>
```

`set` takes a TOML literal; quote strings, lists, or inline tables for the shell. Whole lists and tables are replaced,
not merged. `unset` restores the default and remains authoritative over the file; it is refused if the resulting
configuration is invalid, for example when a runner with project bindings has no `agents`. The CLI reads the revision
before writing; if another writer wins, reread and retry deliberately.

Human clients can read `GET /runners/{runner_id}/api/settings` and `GET /runners/{runner_id}/api/settings/changes`; the
latter accepts `limit` and `before` and returns `next_before` for pagination. A superuser can send
`PATCH /runners/{runner_id}/api/settings` with `If-Match` set to the observed revision and a JSON body such as
`{"set":{"agents":2},"unset":[]}`. Missing or stale revisions, invalid values, unknown or non-writable keys, and
insufficient authority are refused; a refusal does not apply a partial edit. Worker credentials cannot access these
settings. Local Unix-socket operator access has implicit authority.

Add `--host` to any `settings` verb to address the host's own record instead of a runner's; it takes no runner selector,
and naming `--runner` beside it is refused:

```bash
winter runner settings get --host --dir /var/lib/blizzard
winter runner settings set tick_seconds 10 --host --dir /var/lib/blizzard
winter runner settings changes --host --dir /var/lib/blizzard
```

The host's routes are `GET` and `PATCH /api/host/settings` and `GET /api/host/settings/changes`, with the same
authority, `If-Match` and refusals as a runner's. Naming a boot key such as `port` is refused `setting_not_live`, and an
edit that leaves the host's file invalid is refused `settings_invalid`, naming every failing key. Each change row also
carries `record_kind` — `host` for the host's own entries — and `record_key`, and the changes route filters on both.

### Apply and export a document

The host's settings, its workspaces and subscriptions, and its runners' settings can also be kept as one document shaped
like `winter-host.toml`: its host-level live keys, and its `[[runner]]`, `[[workspace]]` and `[[subscription]]` tables.
Export it, preview the change, then apply it:

```bash
winter runner settings export --dir /var/lib/blizzard > host-settings.toml
winter runner settings apply host-settings.toml --dry-run --dir /var/lib/blizzard
winter runner settings apply host-settings.toml --dir /var/lib/blizzard
```

Neither verb takes `--host` or `--runner`: the document is the host's. A `[[runner]]` table names a runner the host
holds by its `id`; a `[[workspace]]` names its record by `id` and a `[[subscription]]` by `slug`. An entry sets only the
keys it states, and a record the document leaves out is never touched or retired. A stated workspace or subscription the
host does not hold is created, and a retired one is enabled. Apply never unsets a key; use `settings unset` for that.
Adding or retiring a runner is not an apply's: see
[runner retirement and reset](./runner-auth.md#adding-and-retiring-a-hosts-runners).

The apply is one transaction, and any refusal fails the whole document and writes nothing. It refuses a runner id the
host does not hold (`runner_unknown`), a boot key (`setting_not_live`), an undeclared key (`setting_unknown`), an
immutable key that differs from the record's (`setting_immutable`), and a malformed document or a value that leaves the
host's file invalid (`settings_invalid`). Each refusal names the entry by `record_kind` and `record_key`. Every change
row an apply writes carries door `apply` and one `apply_id`; `--dry-run` answers the same outcomes, with a `null`
`apply_id`, and writes nothing. A document that writes nothing answers a `null` `apply_id` too.

Export states every entry not at its default: the host's, each hosted runner's under its `id`, and every active
workspace and subscription whole. It is not a backup of boot settings. Applying an export back answers every outcome
`unchanged` and writes no change row.

Over HTTP a superuser sends `POST /api/host/settings/apply` with the document as a JSON object, and `?dry_run=true` to
preview it; the answer lists one outcome per host key, per stated record and per stated runner. Human clients read
`GET /api/host/settings/export`.

## The Settings tab

The runner panel's Settings tab, at `/settings`, shows the host's settings and each hosted runner's, the host's
workspaces and subscriptions, and a History. Each settings record lists its keys with their value, source and lifetime,
and its `in_force` line: the revision in use and since when, a newer written revision as pending until a pass takes it
up, and a failed rebuild with its revision and error while the last good revision stays in force (see
[lifetimes and status](#lifetimes-and-status)). If the settings cannot be resolved, the record shows `settings_error` in
place of its keys. A runner its host does not serve (starting, halted, failed to start, or retired) shows why in place
of its settings and its History, and is read once its host serves it. Each workspace and subscription opens to its
state, its settings and its own change history. History shows each settings record's change log, the host's only its own
entries.

Only a session the session read, `GET /api/auth/session`, reports as `superuser: true` sees edit controls; every session
on an ungated host does. They are an edit of a `pass` or `session` key, reset to default, and a workspace's or
subscription's create, edit, retire and enable. Every other signed-in user reads the same panels with none. A key's edit
takes the value as typed for a text key, while a key with no value reads it as JSON when it parses and as text
otherwise. An edit is sent with the revision read when it opened. If another writer changed it since, the edit is
refused and the draft kept, but it is not retried against the newer revision: cancel and reopen the dialog, then reapply
your changes. Any other refusal names its key and reason beside it. Apply and export stay with the
[CLI](#apply-and-export-a-document).

## Retirement and recovery

Retiring a runner can leave its identity alongside retained settings and history. An unconfigured retained identity
still triggers the wrong-store guard: stop the owned host and run
`winter-fleet runner store reset <host-directory> --runner <retired-runner-id>` to archive that identity and its scoped
rows before restarting configured siblings; its outbox counters stay in the original store. This is cleanup, not
automatic retirement-aware resolution or a way to restore a retired runner by archive ingest. See
[runner retirement and reset](./runner-auth.md#adding-and-retiring-a-hosts-runners).

## Host timing and tools

### `tick_seconds`

Default: `30.0` seconds between ticks. Shorten the wait to pick up work sooner or lengthen it to poll less often.

Set this shorter than the hub's [`runner_offline_after_seconds`](./hub-settings.md#runner_offline_after_seconds) so the
runner checks in more often than the hub calls it offline. Neither daemon checks its value against the other's setting.

### `hub_timeout_seconds`

Default: `30.0` seconds each call a runner's loop makes to the hub may wait, set as a positive number. Raise it for a
slow link or a slow hub; lower it to give up on an unreachable hub sooner and get on with the tick. It applies from the
next pass, and to the operator verbs that run a pass of their own.

### `shutdown_drain_seconds`

Default: `60.0` seconds, set as a positive number. A graceful shutdown interrupts each in-flight worker and waits up to
this long, one budget across a runner's workers, before killing those still running; a host with several runners drains
them one after another. A pause gives its interrupted worker the same time. Raise it to give workers longer to report
their spend; lower it to stop sooner. It is read when a shutdown starts, and by each pass for a parked worker. A service
manager bounds the whole stop: the shipped systemd unit's `TimeoutStopSec=120` leaves room for the default, so raise it
along with this key (see [Graceful restart](./recovery.md#graceful-restart)).

### `tools.env_passthrough`

Default: `[]` extra environment variable names. Add names to pass their values to host tools such as workspace
provisioning and credential renewal.

### `tools.path_prepend`

Default: `[]` directories. Put a directory earlier in this list to prefer its executables over those on the host's
inherited `PATH`.

### `auth.session_seconds`

Default: `28800` seconds (8 hours). Sets how long a sign-in to the runner's pages lasts: both the session's expiry and
its cookie's lifetime. Shorten it to make people sign in again sooner or lengthen it to bounce through the hub less
often. A change applies to the next sign-in; a session already minted keeps its expiry. A longer session does not keep a
person in longer once the hub stops granting them: the host checks each person with the hub again, so a lost grant is
felt within 15 minutes while the hub answers and up to an hour while it cannot be reached
([human-auth.md](./human-auth.md#checking-a-signed-in-person-again)).

## The host's mark

### `mark.emoji`

Default: `null`. Set one emoji to mark the host wherever the fleet lists it. A host's mark is an emoji or an image:
unset `mark.icon_file` before you set this. [Marks](./marks.md#marking-a-host-and-a-runner) has the rules and the
commands.

### `mark.icon_file`

Default: `null`. Set the path of a PNG or WebP file of at most 32 KiB to mark the host with an image. Relative paths
start at the host root. A write that sets a missing or unusable file is refused; one that goes missing later leaves the
mark the hub holds.

## Worker liveness

### `workers.hung_after_seconds`

Default: `3600` seconds. A running worker that has shown no activity for longer than this counts as hung: the runner
stops it and retries its step, the runner panel reads it as stale, and a restart after a crash does not resume it. Raise
it when healthy tool calls run longer than this with no evidence the runner can see; lower it to recover a hung worker
sooner. The runner looks for evidence only about once a minute, so a value near or below `60` can stop a worker its
harness reports running. Set a positive whole number of seconds under
[`retention.heartbeat_days`](#retentionheartbeat_days); a value at or above it is refused, naming both keys.

### `workers.no_progress_after_seconds`

Default: `900` seconds, set as a positive whole number. A worker that is observably alive but has made no substantive
progress for longer than this raises one `worker-no-progress` warning in the operational event log. Lower it to hear
about a stall sooner; raise it to stay quiet through long, healthy work. It raises a warning only and never stops the
worker.

## Trace export

### `tracing.sweep_seconds`

Default: `60` seconds between trace sweeps. Shorter intervals export eligible traces sooner but run more sweeps.

### `tracing.settle_seconds`

Default: `300` seconds after a claim ends. Wait longer to include more late spans or shorten the delay for earlier
export.

### `tracing.batch_limit`

Default: `200` completed claims per sweep. Raise the limit to drain a backlog faster or lower it to bound work per
sweep.

### `tracing.max_lag_seconds`

Default: `86400` seconds. A sweep skips older backlog to catch up. Raising the limit keeps more history eligible for
automatic export.

### `tracing.replay_max_window`

Default: `604800` seconds per replay request. Larger windows let the CLI cover the same period in fewer requests.

### `tracing.worker_programs`

Default: `false`. With platform tracing on, enable this to let programs run by workers send their own spans to the
runner.

### `tracing.harness_telemetry`

Default: `false`. With platform tracing on, enable this to direct Claude Code metrics, logs and traces to the runner for
signals without an existing destination.

### `tracing.worker_program_services`

Default: `null`. Map instrumentation scope names to service names to distinguish programs in exported traces. Unlisted
scopes keep their default service names.

## Transcripts and worker output

### `transcripts.ship`

Default: `false`. Enable shipping to send worker transcript content to the hub. With shipping off, the runner still
sends a content-free final record for each open segment.

### `transcripts.chunk_max_bytes`

Default: `null`; the runner allows 67108864 bytes (64 MiB) per chunk when unset. Raise the budget to ship more
serialized records across the chunk's sessions or lower it to stop shipping sooner.

### `transcripts.record_max_bytes`

Declared default: unset (`null`); the effective fallback is 8388608 bytes (8 MiB). Raising it permits larger shipped
records; lowering it shrinks more content before shipping. Keep it at or below the
[hub cap](./hub-settings.md#transcriptsrecord_max_bytes), so the hub accepts every record the runner sends.

### `worker_stdout.retention_days`

Default: `14` days. Increase retention to keep local worker stdout and stderr longer or reduce it to reclaim disk space
sooner.

## Local retention

The runner prunes each of these local stores about once an hour. Each window only sets how old a row must be before it
can go; each store's own keep rules hold at any width. Set each as a positive whole number of days. A narrower window
reclaims runner store space sooner; a wider one keeps more local history to inspect.

### `retention.outbound_days`

Default: `7` days. How long a result the hub has acknowledged stays in the runner's outbound buffer. A row at or above
the oldest result still waiting to send, and an acknowledged submission whose lease has not closed, stay regardless of
age.

### `retention.heartbeat_days`

Default: `1` day. How long a superseded worker heartbeat stays; each lease's newest heartbeat stays regardless of age.
Must exceed [`workers.hung_after_seconds`](#workershung_after_seconds): a value at or below it is refused, naming both
keys, since the hung check reads heartbeats inside that cutoff.

### `retention.execution_observation_days`

Default: `1` day. How long a worker execution observation stays; each lease's newest observation and newest warning stay
regardless of age.

### `retention.usage_sample_days`

Default: `1` day. How long a subscription's external usage sample stays; each subscription's newest sample stays
regardless of age.

### `retention.credential_renewal_days`

Default: `1` day. How long a credential renewal claim and its outcome stay; each subscription's newest claim stays
regardless of age.

## Runner bindings and work selection

### `runner[].name`

Required. Set the runner's name on the host. Changing the name does not change the runner's immutable ID.

### `runner[].mark.emoji`

Default: `null`. Set one emoji to mark the runner wherever the fleet lists it. A runner never takes its host's mark, and
its own is an emoji or an image: unset its `mark.icon_file` before you set this. See
[Marks](./marks.md#marking-a-host-and-a-runner).

### `runner[].mark.icon_file`

Default: `null`. Set the path of a PNG or WebP file of at most 32 KiB to mark the runner with an image, judged as the
host's [`mark.icon_file`](#markicon_file) is. Relative paths start at the host root.

### `runner[].projects[].project`

Required. Name the hub project whose work this binding lets the runner claim. Add bindings to serve more projects.

### `runner[].projects[].workspace`

Required. Name the host workspace in which to run this project's work. Changing the binding directs new work to that
workspace's environments.

### `runner[].agents`

Default: `null`. Set the number of concurrent agent slots shared across the runner's projects. A bound runner needs a
count; raising it allows more workers to run together when environments are available.

### `runner[].queue.strict`

Default: `false`. Enable strict order to wait at a blocked queue head instead of passing it over for later work.

### `runner[].gates`

Default: `[]` node names. Add an agent node to require human judgment of its outcome. Removing the name restores
automatic judgment.

### `runner[].subscription`

Default: `null`. Supply a host subscription's slug to use its samples and shared usage limits. Pace and utilization
checks require a sampled subscription.

### `runner[].runner_prompt`

Default: `""`. Supply inline text to replace the built-in worker preamble when no runner prompt file is set.

### `runner[].runner_prompt_file`

Default: `""`. Set a path to read the preamble from a file instead of inline text. Relative paths start at the runner
root. A missing configured file fails the load.

### `runner[].transcripts_root`

Default: `""`. Set a directory to look for Claude Code transcripts there instead of under the worker's Claude config
home. OpenCode ignores this path.

### `runner[].context.warn_tokens`

Default: `null`. Set a context size in tokens to warn once per claim. A lower threshold warns earlier; leaving it unset
disables sampling for warnings.

### `runner[].context.sample_interval_seconds`

Default: `60` seconds. When context warnings are enabled, shorter intervals check the transcript more often and can
detect a crossing sooner.

### `runner[].judgement.verdict_stale_after_seconds`

Default: `900` seconds. Set how long a verdict request may go, counted from its first launch, before the runner stops
waiting on it. Short of this bound, a request that exits with no usable reply is relaunched without spending a retry;
past it, the request is given up and the attempt fails, and a request still running is killed first. A relaunch never
restarts the count. A shorter bound frees a lease held by a hung judge sooner; a longer one gives a slow judge more
time. Must be a positive whole number.

### `runner[].judgement.check_output_chars`

Default: `4000` characters. Set how many trailing characters of a check's combined output the judge sees as evidence.
Longer output is clipped from the front behind a truncation marker. A larger value shows the judge more of a failing log
at the cost of a larger judge prompt. Must be a positive whole number.

## Spending limits and throttles

### `runner[].cost.chunk_cap_usd`

Default: `null`. Set a cap in US dollars per chunk. A lower cap brings the chunk to human review sooner, at the next
step boundary without interrupting a running worker.

### `runner[].cost.runner_ceiling_usd`

Default: `null`. Set a ceiling in US dollars for the runner's rolling spend. A lower ceiling pauses the runner sooner.
Resuming requires an operator even after spend falls.

### `runner[].cost.window_hours`

Default: `24.0` hours. A longer window counts more past spending toward the runner ceiling. This has no effect without a
ceiling.

### `runner[].throttle.budget.usd`

Default: `null`. Set a budget in US dollars to hold new agent starts while rolling spend meets or exceeds it. Raising
the budget lets more work start before the hold.

### `runner[].throttle.budget.window_hours`

Default: `24.0` hours. A shorter window lets old spending drop out of the throttle budget sooner.

### `runner[].throttle.on_decline`

Default: `"hold"`. Use `"release"` to return declined work to the queue rather than wait in its environment. See
[throttles](./spend.md#throttles) for exceptions.

### `runner[].throttle.on_usage_limit`

Default: `"hold"`. With `"release"`, the runner offers to release the claim while the usage limit still blocks
continuation, unless the chunk is paused by an operator or waiting for an answer. Acceptance requeues the chunk to
restart the step. If the hub refuses or is unreachable, the runner keeps the claim.

### `runner[].throttle.pace.window`

Default: `null`. Name a sampled window such as `"5h"` to pace against its elapsed share instead of the longest window
when pacing is enabled.

### `runner[].throttle.pace.lead_pct`

Default: `5.0` percentage points. A higher lead lets usage run further ahead of elapsed time. A negative lead keeps
usage behind it.

### `runner[].throttle.pace.taper[].from_pct`

Default: `null`. Each taper step requires a spent percentage and a lead. Lower percentages apply the new lead earlier.
Each `from_pct` must exceed the previous step's threshold.

### `runner[].throttle.pace.taper[].lead_pct`

Default: `null`. Required alongside `from_pct` in each taper step. Set the lead in percentage points from that threshold
onward. A smaller lead slows starts as the allowance runs down.

### `runner[].throttle.utilization.below_pct`

Default: `null`. Set a percentage that every selected window's usage must stay below for new starts. A higher threshold
allows more usage before a hold.

### `runner[].throttle.utilization.windows`

Default: `null`. List window labels to check only those windows instead of every reported window. An unreported label
blocks starts; a window reported as unlimited, or as not started, passes the check.

### `runner[].throttle.schedule.days`

Default: `null`. List weekdays (`mon` through `sun`) to restrict the days on which allowed spans start. Omitting the
list allows every day.

### `runner[].throttle.schedule.hours`

Default: `null`. List spans in host local time to restrict starts within allowed days. Without spans the whole day
qualifies. An overnight span such as `19:00-08:00` belongs to its starting day.

## Provider-overload backoff

When a worker or judge reports its provider overloaded, the runner waits and resumes the same session, as
[recovery](./recovery.md#provider-overload-backoff) describes. A change reaches the next overload recorded, not a wait
already in progress.

### `runner[].overload.backoff_base_seconds`

Default: `60` seconds, set as a positive whole number. The wait after the first overload in a row; each further one
doubles it, up to [the cap](#runneroverloadbackoff_cap_seconds). Raise it to retry a struggling provider less often;
lower it to resume sooner.

### `runner[].overload.backoff_cap_seconds`

Default: `900` seconds, set as a positive whole number at least [the base wait](#runneroverloadbackoff_base_seconds).
The longest one wait grows. Raise it to let a long run of overloads keep spacing out; lower it to bound how long a chunk
sits idle.

### `runner[].overload.attempts`

Default: `5`, set as a positive whole number. The overload in a row that stops backing off and takes the ordinary path
instead, so `1` never waits. Raise it to ride out a longer outage; lower it to reach the ordinary judgement sooner.

## Harnesses and worker environments

### `runner[].claude_code.binary`

Default: `"claude"`. Names the Claude Code executable. A missing or non-executable binary makes the harness unavailable.

### `runner[].claude_code.default_model`

Default: `"claude-opus-5"`. Names the model a Claude Code worker runs on when neither its graph nor its chunk names one.
It is always passed explicitly, so a worker never falls back to the operator's own Claude Code default. Must be a
non-empty string.

### `runner[].claude_code.enabled`

Default: `true`. Set to `false` to exclude Claude Code from new work and the capabilities advertised to the hub.

### `runner[].claude_code.transcript.max_file_bytes`

Default: `67108864` bytes (64 MiB). Caps how much of any one Claude Code transcript file, or subagent file, a read from
the start takes; a longer file is read from its tail and reported truncated. This bounds bytes read, not memory: parsed
transcripts take several times their raw size. Must be a positive whole number.

### `runner[].claude_code.transcript.max_batch_bytes`

Default: `8388608` bytes (8 MiB). Caps the bytes one incremental transcript read takes across the session file and its
subagent files; the rest is picked up by the next read. It also limits how many subagent files a read from the start
opens. A larger value catches up a busy session in fewer reads at the cost of larger ones. Must be a positive whole
number.

### `runner[].claude_code.transcript.context_tail_bytes`

Default: `1048576` bytes (1 MiB). Sets the first tail window a context-size reading scans for the newest model turn. A
window holding no turn is widened, up to `max_file_bytes`. Must be a positive whole number.

### `runner[].effort.aliases`

Default: `null`. Maps effort aliases to Claude Code effort levels. The standard `low`, `medium`, `high`, and `max`
levels need no mapping.

### `runner[].harness.autonomy`

Default: `null`. Resolves to `dangerous` unless a legacy permission override applies. Choose `normal`, `auto`, or
`dangerous` to control [tool permissions](./worker-spawn.md#harness-autonomy) on unattended invocations.

### `runner[].harness.config_dir`

Default: `null`. Set an absolute directory to load an operator-owned harness configuration bundle. `~` expands to the
operator's home.

### `runner[].harness.identity_timeout_seconds`

Default: `60` seconds. Set how long a fresh worker launch waits for the harness to report its session id. A launch that
reports none in time is killed and its attempt fails. Most harnesses report at once; OpenCode reports only after a
handshake, and this wait holds up the runner's pass while it lasts. Must be a positive number. The selftest always waits
the default.

### `runner[].models.aliases`

Default: `null`. Adds or overrides Claude Code model mappings. The built-in tiers map `frontier` to `fable`, `advanced`
to `opus`, and `basic` to `sonnet`.

### `runner[].models.supported`

Default: `null`. Accepts native Claude Code names matching `fable`, `opus`, `sonnet`, `haiku`, or `claude-*`. A supplied
list replaces those patterns; `[]` accepts no native names. Alias targets bypass this check.

### `runner[].opencode.auth_path`

Default: `null`. Overrides the credential file checked for OpenCode 1 health. The runner otherwise looks for
`opencode/auth.json` under the worker's `XDG_DATA_HOME` or `~/.local/share`. OpenCode 2 ignores this setting.

### `runner[].opencode.binary`

Default: `"opencode"`. Names the executable whose version selects the OpenCode 1 or 2 binding. A missing,
non-executable, or incompatible binary makes the harness unavailable.

### `runner[].opencode.effort.aliases`

Default: `null`. Maps effort names to OpenCode model variants. Without an alias, `low`, `medium`, `high`, and `max` pass
through as variant names. The runner ignores other effort names unless you map them.

### `runner[].opencode.enabled`

Default: `true`. Set to `false` to exclude OpenCode from new work and the capabilities advertised to the hub.

### `runner[].opencode.models.aliases`

Default: `null`. Maps model tiers to OpenCode `provider/model` names. OpenCode has no built-in mappings; unmapped tiers
are unavailable.

### `runner[].opencode.models.supported`

Default: `null`. Accepts native OpenCode names matching `*/*`. A supplied list replaces that pattern; every entry must
contain `/`. An empty list accepts no native names.

### `runner[].opencode.worker_config_path`

Default: `null`. Uses `opencode-worker-config.json` in the runner root for OpenCode 1 worker permissions and the
heartbeat plugin. Set a path to select another file. OpenCode 2 ignores this setting.

### `runner[].worker.env_passthrough`

Default: `[]`. Adds named daemon environment variables to the base allowlist for workers, judges, resumed sessions,
runner tools, and checks. Named shell checks apply additional credential and identity filters. An `ANTHROPIC_MODEL`
family name is dropped from every child, and the runner's start warns once.

### `runner[].worker.env`

Default: unset. A table of names to string values set in every worker, judge, and resumed session's environment, and in
no runner tool or check. A value here wins a name [`worker.env_file`](#runnerworkerenv_file) also states. A name the
runner writes itself is refused: `PATH`, `CLAUDE_CODE_SHELL`, `TRACEPARENT`, the `OPENCODE_CONFIG` family, the telemetry
names that point a worker at the runner, `WR_FLEET`, `WH_TOKEN`, and every `BLIZZARD_*` and `WINTER_OTEL_*` name. So is
the `ANTHROPIC_MODEL` family, which would override the model a resumed session restores. While runner tracing is on, an
`OTEL_*` name is dropped at each launch with a warning. A change reaches the next launch; a running session keeps its
own. [Worker spawn](./worker-spawn.md#the-worker-environment) shows an example.

### `runner[].worker.env_file`

Default: unset. The absolute path of a file of `KEY=VALUE` lines added to the same worker environments as
[`worker.env`](#runnerworkerenv), which wins a name both state. Blank lines and `#` comments are skipped, and a value is
taken as written, with no expansion. The file is read at each worker launch. An unreadable file fails the launch, naming
the path; a line that is not `KEY=VALUE`, or names a name `worker.env` refuses, fails it naming the path and line.

### `runner[].worker.path_prepend`

Default: `[]`. Prepends existing absolute directories to child processes' `PATH` in listed order. `~` expands at config
load; missing directories produce a startup warning and are skipped.

### `runner[].worker.shell`

Default: `"/bin/bash"`. Sets the shell for Claude Code and OpenCode 1 worker Bash tools. Supply an absolute executable
path; `~` is accepted. A missing or non-executable shell prevents host startup.

### `runner[].node_defaults.retries_max`

Default: `2` retries. Set an integer from `0` to `2147483647` for nodes that omit `retries.max`. Zero escalates the
first budgeted failure without retrying. The runner fixes the budget when it mints the lease. Edits affect new leases.

### `runner[].node_defaults.checks_timeout_seconds`

Default: `600` seconds per check. Set an integer from `1` to `2147483` for agent nodes that omit `checks_timeout`. A
check that exceeds the limit fails. The runner fixes the limit when it mints the lease. Edits affect new leases.

### `runner[].node_defaults.time_limit_seconds`

Default: unset, so there is no time limit. Set an integer from `1` to `2147483647` seconds for agent nodes that omit
[`time_limit_seconds`](./graph-node-keys.md#time_limit_seconds). A worker still running that long after the runner took
the node on is stopped and spends a retry; the last retry escalates. The runner fixes the limit when it takes the node
on, and each retry starts a new one. Edits do not change a limit already fixed.

### `runner[].node_defaults.nudges`

Default: `1` nudge. Set an integer from `0` to `2147483647` for agent nodes that omit `nudges`. Zero judges an exit that
leaves a `produces:` name unsubmitted without resuming the worker. The runner fixes the count when it mints the lease.
Edits affect new leases.

## Workspaces

### `workspace[].base_branch`

Default: `"main"`. Winter checks out this branch when resetting an environment. The basic provider uses it for
repositories without a target-specific base branch.

### `workspace[].envs`

Default: `["e1"]`. Lists the named environments Winter can allocate to work in this workspace.

### `workspace[].git_timeout_seconds`

Default: unset, which bounds each `git` call at `300.0` seconds in a basic workspace and `60.0` in a winter one, and
each `git` read that inspects an environment for its checks at `60.0` in both. Set a positive number of seconds, at most
`2147483`, to bound all of them alike. Raise it for a large repository or a slow remote; lower it to fail a hung call
sooner. A call that outlives it fails the acquisition or check that made it. The git steps that run before a claim stay
at `60.0` seconds. A change reaches the workspace's next calls, except those of a shell check already running, which
keeps the settings it started with.

### `workspace[].max_environments`

Default: `10` environments. Caps the number of environments the basic provider can allocate in this workspace. Must be a
positive integer.

### `workspace[].prompt`

Default: `""`. Supplies inline instructions for sessions in this workspace. Leave all three prompt settings empty to add
no workspace instructions.

### `workspace[].prompt_file`

Default: `""`. Reads workspace instructions from a file instead of `prompt`. Relative paths start at the host root. A
missing file causes a configuration error.

### `workspace[].prompt_package`

Default: `""`. Selects a bundled workspace prompt by name. An unknown name or combining this setting with `prompt` or
`prompt_file` causes a configuration error.

### `workspace[].provider`

Default: `"winter"`. Selects how the runner prepares environments:

- `winter` uses a named pool managed by the Python Winter CLI: the workspace's own `tools/winter-cli`, else the `winter`
  on the host's tool `PATH`.
- `winter-workspace` uses a named pool managed by the Rust Winter CLI. It runs `winter workspace` from that `PATH` in
  the workspace root, and never a vendored `tools/winter-cli`.
- `basic` creates Git worktrees from the declared repositories.

Before a workspace uses `winter-workspace`:

- Pin its `workspace` version in a `.winterrc` at or above the workspace root. Without a pin the launcher takes the
  account's own default, else the latest stable release.
- Install that version as the account the runner service runs as: `winter install workspace <version>`. The launcher
  downloads one it does not hold, which would count against `winter_timeout_seconds`.
  [Giving workers the Runner client](../install.md#giving-workers-the-runner-client) covers the account, `PATH` and
  `.winterrc` lookup.
- Run `winter workspace setup` in the root, which clones the source checkouts environments are created from.
- Move any service configuration out of the Python CLI's `.winter/config/winter-service-<backend>/` directories. The
  Rust CLI refuses them, and preparing an environment then fails at its `service-down` step with the path to use.
- Set `prompt_package = "winter-workspace"` along with `provider`, so workers are told the matching commands. The host
  file only seeds a workspace: change one the host already holds with
  `winter runner workspace edit <id> provider='"winter-workspace"' prompt_package='"winter-workspace"'`
  ([runner-auth.md](./runner-auth.md#the-hosts-workspaces-and-subscriptions)).

### `workspace[].repo[].name`

Required. Names the local directory where the basic provider clones this repository and helps match it to a work target.

### `workspace[].repo[].url`

Required. Sets the Git URL the basic provider clones and checks against the existing clone’s `origin`.

### `workspace[].root`

Default: `""`. Sets the workspace directory. When empty, Winter runs from the host root and the basic provider uses the
`workspace` directory under the host root.

### `workspace[].winter_timeout_seconds`

Default: `120.0` seconds each `winter` call may run, set as a positive number, at most `2147483`. Raise it where
creating or provisioning an environment takes longer; lower it to fail a hung call sooner. A call that outlives it fails
the acquisition that made it. The basic provider makes no `winter` calls. A change reaches the workspace's next calls.

## Subscriptions

### `subscription[].assumed_reset_seconds`

Default: `1800` seconds (30 minutes). When a usage limit names no reset, and no usage sample has placed one, the floor
assumes the reset this long after the limit was met and opens then. Raise it for a plan whose limits run longer, or
lower it to retry sooner. It takes a whole number from `1` to `31622400`.

### `subscription[].credentials_path`

Default: `null`. Overrides the provider’s default credentials file for usage sampling and credential renewal.

### `subscription[].name`

Required. Sets the display name operators see for this subscription. Runners reference the subscription by slug.

### `subscription[].sample_interval_seconds`

Default: `300` seconds between usage samples. Shorter intervals refresh the runner's view of usage sooner but make more
requests to the provider. The runner must read usage more often than the hub calls a reading stale: keep this below the
hub's [`runner_usage_stale_after_seconds`](./hub-settings.md#runner_usage_stale_after_seconds), or a subscription's
usage reads stale between samples.

### `subscription[].unconfirmed_grace_seconds`

Default: `3600` seconds (1 hour). How long past a hold's expected reset the floor waits for a usage sample to confirm
the plan open before it opens on the clock. Raise it for a provider that rolls its counters late, or lower it to resume
sooner when samples are unreliable. It takes a whole number from `1` to `31622400`.

### `subscription[].usage_api_base`

Default: `null`. Overrides the HTTP(S) base URL for usage requests. By default, Anthropic uses
`https://api.anthropic.com` and OpenAI uses `https://chatgpt.com/backend-api`.
