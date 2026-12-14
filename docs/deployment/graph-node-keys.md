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

## `ci_reruns`

Default: the hub's [`node_defaults.ci_reruns`](./hub-settings.md#node_defaultsci_reruns), 1 rerun unless changed. How
many times the node's landing reruns a check that fails on a head commit and also fails on the base branch, before it
treats that check as failed; the count is per check, per head commit, and `0` turns reruns off. More reruns ride out a
flaky base branch; fewer report a broken base sooner. This applies to hub nodes only.

## `retries.max`

Defaults to `runner[].node_defaults.retries_max` (2 retries). Increasing it permits more retries when a runner node
fails; decreasing it exhausts the budget sooner.

## `checks_timeout`

Agent runner nodes fall back to `runner[].node_defaults.checks_timeout_seconds` (600 seconds per check). For shell
runner nodes, the default is 1800 seconds per command; an individual shell check may override it with its own `timeout`.
Increasing the limit allows checks longer to finish; decreasing it times them out sooner. A timeout fails the check. See
[runner checks](../runner-checks.md) for shell check configuration.
