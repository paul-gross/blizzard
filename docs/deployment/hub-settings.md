# Hub settings

See [settings resolution](./settings-resolution.md) for precedence and the tuning inventory.

Hub settings govern the whole hub, independently of any tenant. Hub administrators can inspect and change live
operational settings without restarting the hub. These are not the tenant's `blizzard hub settings` (which names its
default urgency), nor the tenant configuration document ([configuration documents](./config-documents.md)).

## Inspect and edit

```bash
blizzard hub admin settings get
blizzard hub admin settings get auth.login_throttle.capacity
blizzard hub admin settings set auth.login_throttle.capacity 20
blizzard hub admin settings unset auth.login_throttle.capacity
blizzard hub admin settings changes --all
```

`set` takes a TOML value: quote a string as a TOML string inside shell quotes, for example
`blizzard hub admin settings set egress.datasets '["steps", "invocations"]'`. `unset` returns a key to its declared
default; it does not return authority to the file. The listing shows each live key's effective value, source (`entry` or
`default`) and lifetime. `--json` also exposes the settings revision, each key's declared `default`, and write
provenance; a hub older than this field omits `default`. Invalid values and unknown or non-live keys are refused. Writes
validate the resulting configuration together, and a no-op records no change.

The supported live keys are the `pass` lifetime keys in the
[hub configuration contract](../../contracts/config/hub.json). A request or sweep pass reads a consistent settings
snapshot; a change takes effect on subsequent work, not midway through a pass. Only `pass` keys are stored. Boot
settings are not exposed by this interface: edit the file, environment or flags as appropriate and restart the hub to
apply them. Session keys are not exposed either. For live keys, the file seeds an absent entry, not an override of an
existing one; see [upgrade](../upgrade.md#hub-settings-boundary) for migration and rollback.

## On the board

**Settings → Hub settings**, at `/settings/hub` and listed only for a caller holding `settings:admin`, shows the same
keys as one page, grouped by purpose, with a control for each setting's type: a switch, a set of choices, a number with
its unit, or text. Each setting says whether it uses the default or a custom value, and what the default is — "Custom
value. The default is Warn." — with who last wrote it and at which revision. **Reset to default** unsets the key, as
`unset` does: it returns to the declared default, not to a file value. Changes stay unsaved until **Save changes**,
which writes them together as one revision against the revision the page read; if another administrator saved first,
nothing is written and the page says so. **Discard** drops them. The **Revisions** tab lists the change log.

## Documents and history

```bash
blizzard hub admin settings export > hub-settings.toml
blizzard hub admin settings apply hub-settings.toml --dry-run
blizzard hub admin settings apply hub-settings.toml
```

The document uses the same nested keys as the hub configuration, but may contain only live settings. Apply accepts YAML
(`.yaml` or `.yml`), JSON (`.json`), or TOML (`.toml`), selected by file extension; the CLI decodes the file and sends
JSON to the hub. Apply is atomic and sets only the keys present; it never unsets omitted keys. Export defaults to TOML
(`--json` selects JSON) and contains explicitly set live values, including values equal to their declared defaults; it
omits absent and unset entries. It is not a complete replacement or a backup of boot settings: applying it to another
hub leaves that hub's omitted values untouched. Use `unset` explicitly to reset a key. The hub settings change log is
separate from the tenant configuration log; it records changes, their actor, door and revision, and groups an apply by
its apply id.

Over HTTP a hub administrator uses `GET` and `PATCH /api/admin/settings`, `GET /api/admin/settings/changes`,
`POST /api/admin/settings/apply` and `GET /api/admin/settings/export`. `GET` and `PATCH` both answer with the settings
rows; each carries the key's `value`, its declared `default` (absent from older hubs), `source`, `lifetime` and write
provenance. PATCH accepts `set` and `unset` and requires an `If-Match` revision; missing or stale revisions are refused.
`?dry_run=true` previews an apply. Apply selects YAML, JSON, or TOML by `Content-Type` (`application/yaml`,
`application/json`, or `application/toml`); unsupported types are refused. TOML cannot represent null; use JSON or YAML
for it. Quote dates and times as strings: TOML date/time values are not configuration values. TOML export is limited to
values TOML can represent; use `--json` for values such as null. The CLI reads the current revision before a set or
unset. Runner credentials cannot use these routes.

## `auth.session_idle_seconds`

Default: 86400 seconds (24 hours). A sign-in session is refused once it has gone this long without a request; each
request slides it forward. The value is read live, so lowering it also refuses sessions already idle past the new
window.

## `auth.session_max_age_seconds`

Default: 2592000 seconds (30 days). A sign-in session is refused this long after it was minted, however active it is. A
new sign-in cookie carries the same value as its `Max-Age`. The value is read live, so lowering it also refuses sessions
already older than the new cap; raising it lengthens existing sessions only up to their cookie's lifetime.

## Node defaults

The `node_defaults` keys are what a hub node falls back to where its graph authored no value of its own. A node's own
[`bounce_cap`](./graph-node-keys.md#bounce_cap), [`poll_interval`](./graph-node-keys.md#poll_interval),
[`poll_timeout`](./graph-node-keys.md#poll_timeout), [`stuck_after`](./graph-node-keys.md#stuck_after),
[`park_poll_floor_seconds`](./graph-node-keys.md#park_poll_floor_seconds) or
[`ci_reruns`](./graph-node-keys.md#ci_reruns) still wins. Each is read on every pass, so an edit reaches chunks on
graphs minted before it on their next turn.

## `node_defaults.bounce_cap`

Default: 5 bounces. How many kick-backs a visit to a hub node may take before its chunk escalates `bounce-cap`. A larger
cap permits more kick-backs; a smaller one escalates sooner.

## `node_defaults.poll_interval_seconds`

Default: 30 seconds. How often a pending hub node is polled. A longer interval polls the forge less often; a shorter one
notices a change sooner.

## `node_defaults.poll_timeout_seconds`

Default: 10800 seconds (3 hours). How long a hub node stays pending before delivery takes its final pass and gives up. A
longer timeout permits a longer wait for checks or a merge.

## `node_defaults.stuck_after`

Default: 3 turns. How many turns in a row cut off at the pass deadline or build bound escalate a visit
`hub-action-stuck` on its next. An interrupted turn neither counts nor resets the run. A node's own
[`stuck_after`](./graph-node-keys.md#stuck_after) wins, and the escalation names the threshold in force.

## `node_defaults.park_poll_floor_seconds`

Default: 120 seconds. The least interval a visit parked awaiting a merge is polled at, even where its node's poll
interval is shorter. A node's own [`park_poll_floor_seconds`](./graph-node-keys.md#park_poll_floor_seconds) wins. A
higher floor spends less of the forge budget on parked changes; a lower one lands them sooner once merged.

## `node_defaults.ci_reruns`

Default: 1 rerun. How many times landing reruns a check that fails on a change's head commit and also fails on its base
branch, before it treats that check as failed. The count is per check, per head commit. `0` turns reruns off. More
reruns ride out a flaky base branch; fewer report a broken base sooner.

## `action_pass_seconds`

Default: 300 seconds. How long one turn of a hub node's action may run before its pass is cancelled; a pass still
running a short grace later is cut off. A node's own
[`action_timeout_seconds`](./graph-node-keys.md#action_timeout_seconds) wins. A larger value lets a slow action finish;
a smaller one cancels it sooner.

## `route_token_mode`

Default: `"warn"` (mode). `warn` logs a failed claim token or runner identity check and lets the submission proceed.
`enforce` rejects it. When a throttled runner releases a claim, the hub always enforces the check.

## `produces_mode`

Default: `"warn"` (mode). `warn` logs missing explicit artifacts for a node’s `produces:` list and allows the assessment
fallback. `enforce` rejects the completion if the submitted artifacts do not cover every required output. Any Git commit
artifact covers a `git_commit` output, regardless of name.

## `annotation_interval_seconds`

Default: 120 seconds between forge status sweeps. Shorten the interval for fresher annotations or lengthen it to reduce
forge requests. At least one work source must enable `annotate`.

## `close_forge_writes_enabled`

Default: `true` (boolean). Set it to `false` to skip closing delivered items on external forges and posting their close
comments. Turning it back on does not retry skipped closures.

## `runner_offline_after_seconds`

Default: 300 seconds since last contact. Raise it to tolerate longer gaps before the hub marks a runner or host offline.
Lower it to report lost contact sooner.

Set the runner host's [`tick_seconds`](./runner-settings.md#tick_seconds) shorter than this cutoff so the runner checks
in more often than the hub calls it offline. Neither daemon checks its value against the other's setting.

## `auth.login_throttle.enabled`

Default: `true` (boolean). The hub limits login requests by client IP address. Set it to `false` to disable that limit.

## `auth.login_throttle.capacity`

Default: 10 requests per IP address. Raise it to allow a larger burst of login requests. Lower it to start throttling
sooner.

## `auth.login_throttle.refill_seconds`

Default: 6 seconds to replenish one request per IP address. Shorten the interval to allow more login requests over time
or lengthen it to slow the sustained rate.

## Background sweeps

Set each interval to a positive whole number of seconds. A timed sweep recalculates its remaining wait when the interval
changes. A stepped sweep runs only on request. Changing a sweep's `mode` requires a restart.

The board can edit intervals up to 9,007,199,254,740,991 seconds. For larger integers, use
`blizzard hub admin settings get KEY` and `blizzard hub admin settings set KEY SECONDS` to avoid rounding.

## `sweeps.event_derivation.interval_seconds`

Default: 60 seconds. How often the hub derives events from new or changed transcript segments. Shorter intervals make
new events available sooner but increase store reads.

## `sweeps.close_drain.interval_seconds`

Default: 60 seconds. How often the hub attempts pending closures. In either mode, a failed close becomes eligible for
its first retry after one interval. The hub attempts it only when a pass runs. Shorter intervals increase forge traffic.
Each subsequent failure doubles the delay up to one hour. If the interval is an hour or longer, every retry waits one
full interval. A forge rate limit still defers the attempt until the reset.

## `sweeps.tenant_teardown.interval_seconds`

Default: 30 seconds. How often the hub runs another batch of work for each tenant being deleted. Shorter intervals
finish deletion sooner but increase store load.

## `sweeps.cadence.interval_seconds`

Default: 60 seconds. How often the hub checks which scheduled errands are due. Longer intervals reduce store reads but
can delay the start of a run.

## `transcripts.chunk_budget_max_bytes`

Default: 67108864 bytes per chunk (64 MiB). Raise it to store more transcript data across the chunk’s sessions. Lower it
to reject new records sooner as the chunk fills its budget.

## `transcripts.record_max_bytes`

Default: 10485760 bytes (10 MiB). Raising it accepts larger transcript records; lowering it rejects more oversized
records. The hub cap must be at least the [runner cap](./runner-settings.md#transcriptsrecord_max_bytes), so it accepts
every record the runner sends.

## `transcripts.runner_daily_rate_max_bytes`

Default: 2147483648 bytes per runner per rolling 24 hours (2 GiB). Raise it to accept more transcript data from a busy
runner. Lower it to reject records sooner across that runner’s chunks.

## `tracing.sweep_seconds`

Default: 60 seconds between trace export sweeps. Shorten the interval to check for eligible steps more often or lengthen
it to reduce polling.

## `tracing.settle_seconds`

Default: 300 seconds after a step closes. Raise it to give late data more time to arrive. Lower it to export traces
sooner.

## `tracing.batch_limit`

Default: 200 trace items per batch. Closed steps and chunk-level items share this limit. Raise it to process more items
at once or lower it to reduce the work in each batch.

## `tracing.max_lag_seconds`

Default: 86400 seconds (one day). When export falls behind, the hub skips older steps to catch up. Raise the limit to
retain more backlog or lower it to resume nearer the present.

## `tracing.replay_max_window`

Default: 604800 seconds (seven days) per replay. Raise it to allow wider time ranges. Lower it to require smaller replay
requests.

## `egress.datasets`

Default: `["steps", "invocations", "events"]` (list of dataset names). Include a dataset to export it or remove it to
stop exporting it. Keep at least one dataset in the list.

## `egress.extractor_versions`

Default: `"current"` (mode). `current` exports event derivations from the current extractor version only. Choose `all`
to include derivations from older versions too.

## `egress.sweep_seconds`

Default: 60 seconds between data export sweeps. Shorten the interval to pick up eligible data sooner or lengthen it to
poll less often.

## `egress.settle_seconds`

Default: 300 seconds. Raise the delay to leave more time for late data before export. Lower it to include more recent
data in each sweep.

## `egress.batch_limit`

Default: 5000 source records per batch. Raise it to read more records at once or lower it to reduce the work per read. A
source record can produce multiple output rows.

## `egress.max_rows_per_file`

Default: 100000 rows per file. Raise it to allow larger files or lower it to split each partition into smaller files.

## `egress.min_free_bytes`

Default: 1073741824 bytes (1 GiB) of free disk space. Raise the threshold to stop exports sooner as the disk fills.
Lower it to allow writes with less space remaining.

## `egress.backfill_max_window`

Default: 604800 seconds (seven days) per backfill. Raise it to allow wider backfills or lower it to require shorter
windows.

## `delivery_tick_seconds`

Default: 2.0 seconds. This positive number sets the delivery driver’s idle interval. A shorter interval checks for work
sooner at greater resource cost; a longer one reduces idle work but can delay delivery. A change applies at the next
wait, not to a wait already underway. Wakes can shorten the wait, subject to the one-second wake floor.

## `runner_usage_stale_after_seconds`

Default: 900 seconds (15 minutes). How old a runner's or a host's subscription usage reading, or a lapsed-credential
miss, may grow before the hub calls it stale. A runner without a declared subscription roster drops a stale subscription
from its usage, and a stale lapsed-credential miss no longer marks it lapsed. The runner must read usage more often than
the hub calls it stale: keep this above the runner's
[`subscription[].sample_interval_seconds`](./runner-settings.md#subscriptionsample_interval_seconds), or usage reads
stale between samples. A change applies to the next request.
