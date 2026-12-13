# Settings resolution

## Resolution order

| Value                 | Precedence, first to last                                                                                                                               |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Boot key              | CLI flag, then its named environment variable, then file, then default.                                                                                 |
| Pass or session key   | Stored entry, then default; a file seeds only a key with no entry. An explicitly unset entry resolves to the default and still prevents file reseeding. |
| Node value            | Authored node key, then its default.                                                                                                                    |
| Record field          | Record field, then default.                                                                                                                             |
| Captured landing term | The term captured on the visit's first turn holds until the visit ends.                                                                                 |
| Worker environment    | Passthrough names and the base allowlist; see [worker spawn](./worker-spawn.md).                                                                        |

The default is the one the key or field declares; a dependent effective default is explained in its account. The planned
`node_defaults` chain, `action_timeout_seconds`, `worker.env`, and `worker.env_file` are **not available in this
version**. Once implemented, a node's daemon `node_defaults` will sit between the node key and its default, except
`action_timeout_seconds`, which falls back to `action_pass_seconds`. Worker environment precedence will be `worker.env`,
`worker.env_file`, passthrough, then base allowlist.

## Every tuning knob

Registry rows cover live `pass` and `session` declarations, including settings whose detailed account is pending.
`UNDOCUMENTED` means that account has not yet been written, not that the setting is unavailable. `required` means the
declaration requires a value and has no default; `null` means an optional declaration is unset by default. Some
consumers resolve an unset value to an effective default. Declarers identify the registry or model, including where
names overlap.

| Knob                                       | Where it lives     | Default                            | Level        | Account                                                             |
| ------------------------------------------ | ------------------ | ---------------------------------- | ------------ | ------------------------------------------------------------------- |
| `action_pass_seconds`                      | `HUB_REGISTRY`     | `300`                              | hub          | UNDOCUMENTED                                                        |
| `sweeps.event_derivation.interval_seconds` | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepsevent_derivationinterval_seconds) |
| `sweeps.close_drain.interval_seconds`      | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepsclose_draininterval_seconds)      |
| `sweeps.tenant_teardown.interval_seconds`  | `HUB_REGISTRY`     | `30`                               | hub          | [Account](./hub-settings.md#sweepstenant_teardowninterval_seconds)  |
| `sweeps.cadence.interval_seconds`          | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepscadenceinterval_seconds)          |
| `annotation_interval_seconds`              | `HUB_REGISTRY`     | `120`                              | hub          | UNDOCUMENTED                                                        |
| `auth.login_throttle.capacity`             | `HUB_REGISTRY`     | `10`                               | hub          | UNDOCUMENTED                                                        |
| `auth.login_throttle.enabled`              | `HUB_REGISTRY`     | `true`                             | hub          | UNDOCUMENTED                                                        |
| `auth.login_throttle.refill_seconds`       | `HUB_REGISTRY`     | `6`                                | hub          | UNDOCUMENTED                                                        |
| `close_forge_writes_enabled`               | `HUB_REGISTRY`     | `true`                             | hub          | UNDOCUMENTED                                                        |
| `egress.backfill_max_window`               | `HUB_REGISTRY`     | `604800`                           | hub          | UNDOCUMENTED                                                        |
| `egress.batch_limit`                       | `HUB_REGISTRY`     | `5000`                             | hub          | UNDOCUMENTED                                                        |
| `egress.datasets`                          | `HUB_REGISTRY`     | `["steps","invocations","events"]` | hub          | UNDOCUMENTED                                                        |
| `egress.extractor_versions`                | `HUB_REGISTRY`     | `"current"`                        | hub          | UNDOCUMENTED                                                        |
| `egress.max_rows_per_file`                 | `HUB_REGISTRY`     | `100000`                           | hub          | UNDOCUMENTED                                                        |
| `egress.min_free_bytes`                    | `HUB_REGISTRY`     | `1073741824`                       | hub          | UNDOCUMENTED                                                        |
| `egress.settle_seconds`                    | `HUB_REGISTRY`     | `300`                              | hub          | UNDOCUMENTED                                                        |
| `egress.sweep_seconds`                     | `HUB_REGISTRY`     | `60`                               | hub          | UNDOCUMENTED                                                        |
| `produces_mode`                            | `HUB_REGISTRY`     | `"warn"`                           | hub          | UNDOCUMENTED                                                        |
| `route_token_mode`                         | `HUB_REGISTRY`     | `"warn"`                           | hub          | UNDOCUMENTED                                                        |
| `runner_offline_after_seconds`             | `HUB_REGISTRY`     | `300`                              | hub          | UNDOCUMENTED                                                        |
| `tracing.batch_limit`                      | `HUB_REGISTRY`     | `200`                              | hub          | UNDOCUMENTED                                                        |
| `tracing.max_lag_seconds`                  | `HUB_REGISTRY`     | `86400`                            | hub          | UNDOCUMENTED                                                        |
| `tracing.replay_max_window`                | `HUB_REGISTRY`     | `604800`                           | hub          | UNDOCUMENTED                                                        |
| `tracing.settle_seconds`                   | `HUB_REGISTRY`     | `300`                              | hub          | UNDOCUMENTED                                                        |
| `tracing.sweep_seconds`                    | `HUB_REGISTRY`     | `60`                               | hub          | UNDOCUMENTED                                                        |
| `transcripts.chunk_budget_max_bytes`       | `HUB_REGISTRY`     | `67108864`                         | hub          | UNDOCUMENTED                                                        |
| `transcripts.record_max_bytes`             | `HUB_REGISTRY`     | `10485760`                         | hub          | [Account](./hub-settings.md#transcriptsrecord_max_bytes)            |
| `transcripts.runner_daily_rate_max_bytes`  | `HUB_REGISTRY`     | `2147483648`                       | hub          | UNDOCUMENTED                                                        |
| `runner[].agents`                          | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].claude_code.binary`              | `HOST_REGISTRY`    | `"claude"`                         | harness      | UNDOCUMENTED                                                        |
| `runner[].claude_code.enabled`             | `HOST_REGISTRY`    | `true`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].context.sample_interval_seconds` | `HOST_REGISTRY`    | `60`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].context.warn_tokens`             | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].cost.chunk_cap_usd`              | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].cost.runner_ceiling_usd`         | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].cost.window_hours`               | `HOST_REGISTRY`    | `24.0`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].effort.aliases`                  | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].gates`                           | `HOST_REGISTRY`    | `[]`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].harness.autonomy`                | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].harness.config_dir`              | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].models.aliases`                  | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].models.supported`                | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].name`                            | `HOST_REGISTRY`    | `required`                         | runner       | UNDOCUMENTED                                                        |
| `runner[].opencode.auth_path`              | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.binary`                 | `HOST_REGISTRY`    | `"opencode"`                       | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.effort.aliases`         | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.enabled`                | `HOST_REGISTRY`    | `true`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.models.aliases`         | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.models.supported`       | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].opencode.worker_config_path`     | `HOST_REGISTRY`    | `null`                             | harness      | UNDOCUMENTED                                                        |
| `runner[].projects[].project`              | `HOST_REGISTRY`    | `required`                         | runner       | UNDOCUMENTED                                                        |
| `runner[].projects[].workspace`            | `HOST_REGISTRY`    | `required`                         | runner       | UNDOCUMENTED                                                        |
| `runner[].queue.strict`                    | `HOST_REGISTRY`    | `false`                            | runner       | UNDOCUMENTED                                                        |
| `runner[].runner_prompt`                   | `HOST_REGISTRY`    | `""`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].runner_prompt_file`              | `HOST_REGISTRY`    | `""`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].subscription`                    | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.budget.usd`             | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.budget.window_hours`    | `HOST_REGISTRY`    | `24.0`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.on_decline`             | `HOST_REGISTRY`    | `"hold"`                           | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.on_usage_limit`         | `HOST_REGISTRY`    | `"hold"`                           | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.pace.lead_pct`          | `HOST_REGISTRY`    | `5.0`                              | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.pace.taper[].from_pct`  | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.pace.taper[].lead_pct`  | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.pace.window`            | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.schedule.days`          | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.schedule.hours`         | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.utilization.below_pct`  | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].throttle.utilization.windows`    | `HOST_REGISTRY`    | `null`                             | runner       | UNDOCUMENTED                                                        |
| `runner[].transcripts_root`                | `HOST_REGISTRY`    | `""`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].worker.env_passthrough`          | `HOST_REGISTRY`    | `[]`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].worker.path_prepend`             | `HOST_REGISTRY`    | `[]`                               | runner       | UNDOCUMENTED                                                        |
| `runner[].worker.shell`                    | `HOST_REGISTRY`    | `"/bin/bash"`                      | runner       | UNDOCUMENTED                                                        |
| `subscription[].credentials_path`          | `HOST_REGISTRY`    | `null`                             | subscription | UNDOCUMENTED                                                        |
| `subscription[].name`                      | `HOST_REGISTRY`    | `required`                         | subscription | UNDOCUMENTED                                                        |
| `subscription[].sample_interval_seconds`   | `HOST_REGISTRY`    | `300`                              | subscription | UNDOCUMENTED                                                        |
| `subscription[].usage_api_base`            | `HOST_REGISTRY`    | `null`                             | subscription | UNDOCUMENTED                                                        |
| `tick_seconds`                             | `HOST_REGISTRY`    | `30.0`                             | host         | UNDOCUMENTED                                                        |
| `tools.env_passthrough`                    | `HOST_REGISTRY`    | `[]`                               | host         | UNDOCUMENTED                                                        |
| `tools.path_prepend`                       | `HOST_REGISTRY`    | `[]`                               | host         | UNDOCUMENTED                                                        |
| `tracing.batch_limit`                      | `HOST_REGISTRY`    | `200`                              | host         | UNDOCUMENTED                                                        |
| `tracing.harness_telemetry`                | `HOST_REGISTRY`    | `false`                            | host         | UNDOCUMENTED                                                        |
| `tracing.max_lag_seconds`                  | `HOST_REGISTRY`    | `86400`                            | host         | UNDOCUMENTED                                                        |
| `tracing.replay_max_window`                | `HOST_REGISTRY`    | `604800`                           | host         | UNDOCUMENTED                                                        |
| `tracing.settle_seconds`                   | `HOST_REGISTRY`    | `300`                              | host         | UNDOCUMENTED                                                        |
| `tracing.sweep_seconds`                    | `HOST_REGISTRY`    | `60`                               | host         | UNDOCUMENTED                                                        |
| `tracing.worker_program_services`          | `HOST_REGISTRY`    | `null`                             | host         | UNDOCUMENTED                                                        |
| `tracing.worker_programs`                  | `HOST_REGISTRY`    | `false`                            | host         | UNDOCUMENTED                                                        |
| `transcripts.chunk_max_bytes`              | `HOST_REGISTRY`    | `null`                             | host         | UNDOCUMENTED                                                        |
| `transcripts.record_max_bytes`             | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#transcriptsrecord_max_bytes)         |
| `transcripts.ship`                         | `HOST_REGISTRY`    | `false`                            | host         | UNDOCUMENTED                                                        |
| `worker_stdout.retention_days`             | `HOST_REGISTRY`    | `14`                               | host         | UNDOCUMENTED                                                        |
| `workspace[].base_branch`                  | `HOST_REGISTRY`    | `"main"`                           | workspace    | UNDOCUMENTED                                                        |
| `workspace[].envs`                         | `HOST_REGISTRY`    | `["e1"]`                           | workspace    | UNDOCUMENTED                                                        |
| `workspace[].max_environments`             | `HOST_REGISTRY`    | `10`                               | workspace    | UNDOCUMENTED                                                        |
| `workspace[].prompt`                       | `HOST_REGISTRY`    | `""`                               | workspace    | UNDOCUMENTED                                                        |
| `workspace[].prompt_file`                  | `HOST_REGISTRY`    | `""`                               | workspace    | UNDOCUMENTED                                                        |
| `workspace[].prompt_package`               | `HOST_REGISTRY`    | `""`                               | workspace    | UNDOCUMENTED                                                        |
| `workspace[].provider`                     | `HOST_REGISTRY`    | `"winter"`                         | workspace    | UNDOCUMENTED                                                        |
| `workspace[].repo[].name`                  | `HOST_REGISTRY`    | `required`                         | workspace    | UNDOCUMENTED                                                        |
| `workspace[].repo[].url`                   | `HOST_REGISTRY`    | `required`                         | workspace    | UNDOCUMENTED                                                        |
| `workspace[].root`                         | `HOST_REGISTRY`    | `""`                               | workspace    | UNDOCUMENTED                                                        |
| `bounce_cap`                               | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#bounce_cap)                          |
| `poll_interval`                            | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#poll_interval)                       |
| `poll_timeout`                             | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#poll_timeout)                        |
| `retries.max`                              | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#retriesmax)                          |
| `checks_timeout`                           | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#checks_timeout)                      |
| `park_timeout_hours`                       | `RepositoryFields` | `null`                             | repository   | [Account](./repositories.md#park_timeout_hours)                     |

## Pairs

| First                                                                               | Second                                                                                  | Rule                                                                                           |
| ----------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| [Hub `transcripts.record_max_bytes`](./hub-settings.md#transcriptsrecord_max_bytes) | [Host `transcripts.record_max_bytes`](./runner-settings.md#transcriptsrecord_max_bytes) | The hub cap must be at least the runner cap, so the hub accepts every record the runner sends. |

## Left in code

Everything else stays in code until there is a reason to promote it:

- Load-bearing correctness constants, including the usage-limit retention window, and numbers tied to harness behavior,
  including Claude Code's heartbeat, admitted versions and OpenCode compaction reserve.
- Shutdown waits for the web server, action loop and trace sending.
- Short internal polls, waits and settle times, including OpenCode identity and driver waits.
- Database and server tuning: SQLite lock waits and memory sizes, HTTP and live-update keepalive.
- Housekeeping batch and pass limits, full-pass and pruning intervals, buffered transcript bytes and trace rate limit.
- Ratios to settings, such as usage-reading freshness in sample intervals.
- Display and judgment margins: hub contact staleness, reconciliation floor and action-pass grace.
- Retry details: close-drain caps and limits, outage backoff, forge rate-limit fallback and optimistic-write retries.
- Sign-in timing: browser and CLI code validity, session expiry extension, runner tokens and clock allowance.
- Other call timeouts: other hub calls, pre-claim `WORKTREE_GIT_TIMEOUT`, sign-in, forge, subscription and harness
  calls.
- Caches and memo windows: forge repository and token checks, OpenAI renewal lead and harness health refresh.
- Other small values: page and cache sizes, display limits, transcript shrinking, worker checks, failed-pass waits, CLI
  timeouts, selftest and compatibility tooling.
