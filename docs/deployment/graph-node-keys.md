# Graph node tuning keys

See [settings resolution](./settings-resolution.md) for precedence and the tuning inventory. These are authored on the
graph node.

## `bounce_cap`

Default: the hub's [`node_defaults.bounce_cap`](./hub-settings.md#node_defaultsbounce_cap), 5 bounces unless changed. A
larger cap permits more kick-backs before escalation; a smaller cap escalates sooner. This applies to hub nodes.

## `poll_interval`

Default: the hub's [`node_defaults.poll_interval_seconds`](./hub-settings.md#node_defaultspoll_interval_seconds), 30
seconds unless changed. Increasing the interval polls less often; decreasing it checks pending work more frequently.
This applies to hub nodes.

## `poll_timeout`

Default: the hub's [`node_defaults.poll_timeout_seconds`](./hub-settings.md#node_defaultspoll_timeout_seconds), 10800
seconds (3 hours) unless changed. Increasing the timeout permits a longer pending wait; decreasing it times out sooner.
This applies to hub nodes.

## `stuck_after`

Default: the hub's [`node_defaults.stuck_after`](./hub-settings.md#node_defaultsstuck_after), 3 turns unless changed.
The unit is turns cut off in a row. A larger value lets more turns be cut off before the chunk goes to a person; a
smaller value sends it sooner. This applies to hub nodes only.

## `park_poll_floor_seconds`

Default: the hub's [`node_defaults.park_poll_floor_seconds`](./hub-settings.md#node_defaultspark_poll_floor_seconds),
120 seconds unless changed. It is the shortest time, in seconds, between polls of a chunk parked awaiting a merge. A
larger value polls a parked chunk less often; a smaller value checks it more often. This applies to hub nodes only.

## `action_timeout_seconds`

Default: the hub's [`action_pass_seconds`](./hub-settings.md#action_pass_seconds), 300 seconds unless changed. It is how
long, in seconds, one turn of the node's action may run before its pass is cancelled; a pass still running a short grace
later is cut off. A larger value lets a slow action finish; a smaller value cancels it sooner. This applies to hub nodes
only.

## `ci_reruns`

Default: the hub's [`node_defaults.ci_reruns`](./hub-settings.md#node_defaultsci_reruns), 1 rerun unless changed. How
many times the node's landing reruns a check that fails on a head commit and also fails on the base branch, before it
treats that check as failed; the count is per check, per head commit, and `0` turns reruns off. More reruns ride out a
flaky base branch; fewer report a broken base sooner. This applies to hub nodes only.

## `retries.max`

Defaults to `runner[].node_defaults.retries_max` (2 retries). Increasing it permits more retries when a runner node
fails; decreasing it exhausts the budget sooner.

## `nudges`

Defaults to `runner[].node_defaults.nudges` (1 nudge). How many times, per attempt, the runner resumes a worker that
exits with a `produces:` name unsubmitted, reminding it to submit, before it judges the exit; `0` judges at once. An
exit past the node's [time limit](#time_limit_seconds) is judged without a nudge. More nudges give a forgetful worker
more chances; fewer reach judgement sooner. This applies to agent runner nodes only.

## `checks_timeout`

Agent runner nodes fall back to `runner[].node_defaults.checks_timeout_seconds` (600 seconds per check). For shell
runner nodes, the default is 1800 seconds per command; an individual shell check may override it with its own `timeout`.
Increasing the limit allows checks longer to finish; decreasing it times them out sooner. A timeout fails the check. See
[runner checks](../runner-checks.md) for shell check configuration.

## `time_limit_seconds`

Defaults to [`runner[].node_defaults.time_limit_seconds`](./runner-settings.md#runnernode_defaultstime_limit_seconds),
which is unset unless changed; with neither set, there is no time limit. A whole number of seconds from `1` to
`2147483647` bounds each try at the node on the wall clock, from the moment its runner takes the node on. A worker
running past the limit is stopped and spends a retry; the last retry escalates. Increasing it gives a slow worker
longer; decreasing it stops a stuck one sooner. This applies to agent runner nodes; a hub node or a shell runner node
that declares it is refused at mint.
