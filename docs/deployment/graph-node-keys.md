# Graph node tuning keys

See [settings resolution](./settings-resolution.md) for precedence and the tuning inventory. These are authored on the
graph node.

## `bounce_cap`

Default: 5 bounces. A larger cap permits more kick-backs before escalation; a smaller cap escalates sooner. This applies
to hub nodes.

## `poll_interval`

Default: 30 seconds. Increasing the interval polls less often; decreasing it checks pending work more frequently. This
applies to hub nodes.

## `poll_timeout`

Default: 10800 seconds (3 hours). Increasing the timeout permits a longer pending wait; decreasing it times out sooner.
This applies to hub nodes.

## `retries.max`

Default: 2 retries. Increasing it permits more retries of a failed runner attempt; decreasing it exhausts the budget
sooner.

## `checks_timeout`

For agent runner nodes, the default is 600 seconds per check. For shell runner nodes, the default is 1800 seconds per
command; an individual shell check may override it with its own `timeout`. Increasing the limit allows checks longer to
finish; decreasing it times them out sooner. A timeout fails the check. See [runner checks](../runner-checks.md) for
shell check configuration.
