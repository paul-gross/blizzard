# Settings resolution

## Resolution order

| Value                 | Precedence, first to last                                                                                                                               |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Boot key              | CLI flag, then its named environment variable, then file, then default.                                                                                 |
| Pass or session key   | Stored entry, then default; a file seeds only a key with no entry. An explicitly unset entry resolves to the default and still prevents file reseeding. |
| Node value            | Authored node key, then the hub's `node_defaults` setting, then that setting's default.                                                                 |
| Record field          | Record field, then default.                                                                                                                             |
| Captured landing term | The term captured on the visit's first turn holds until the visit ends.                                                                                 |
| Worker environment    | `worker.env`, then `worker.env_file`, then passthrough names and the base allowlist; see [worker spawn](./worker-spawn.md).                             |

The default is the one the key or field declares; a dependent effective default is explained in its account. A hub
node's `action_timeout_seconds` falls back to the hub setting `action_pass_seconds`.

## Every tuning knob

Registry rows cover live `pass` and `session` declarations. `required` means the declaration requires a value and has no
default; `null` means an optional declaration is unset by default. Some consumers resolve an unset value to an effective
default. Declarers identify the registry or model, including where names overlap.

| Knob                                                 | Where it lives     | Default                            | Level        | Account                                                                       |
| ---------------------------------------------------- | ------------------ | ---------------------------------- | ------------ | ----------------------------------------------------------------------------- |
| `action_pass_seconds`                                | `HUB_REGISTRY`     | `300`                              | hub          | [Account](./hub-settings.md#action_pass_seconds)                              |
| `sweeps.event_derivation.interval_seconds`           | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepsevent_derivationinterval_seconds)           |
| `sweeps.close_drain.interval_seconds`                | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepsclose_draininterval_seconds)                |
| `sweeps.tenant_teardown.interval_seconds`            | `HUB_REGISTRY`     | `30`                               | hub          | [Account](./hub-settings.md#sweepstenant_teardowninterval_seconds)            |
| `sweeps.cadence.interval_seconds`                    | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#sweepscadenceinterval_seconds)                    |
| `annotation_interval_seconds`                        | `HUB_REGISTRY`     | `120`                              | hub          | [Account](./hub-settings.md#annotation_interval_seconds)                      |
| `auth.login_throttle.capacity`                       | `HUB_REGISTRY`     | `10`                               | hub          | [Account](./hub-settings.md#authlogin_throttlecapacity)                       |
| `auth.login_throttle.enabled`                        | `HUB_REGISTRY`     | `true`                             | hub          | [Account](./hub-settings.md#authlogin_throttleenabled)                        |
| `auth.login_throttle.refill_seconds`                 | `HUB_REGISTRY`     | `6`                                | hub          | [Account](./hub-settings.md#authlogin_throttlerefill_seconds)                 |
| `auth.session_idle_seconds`                          | `HUB_REGISTRY`     | `86400`                            | hub          | [Account](./hub-settings.md#authsession_idle_seconds)                         |
| `auth.session_max_age_seconds`                       | `HUB_REGISTRY`     | `2592000`                          | hub          | [Account](./hub-settings.md#authsession_max_age_seconds)                      |
| `close_forge_writes_enabled`                         | `HUB_REGISTRY`     | `true`                             | hub          | [Account](./hub-settings.md#close_forge_writes_enabled)                       |
| `delivery_tick_seconds`                              | `HUB_REGISTRY`     | `2.0`                              | hub          | [Account](./hub-settings.md#delivery_tick_seconds)                            |
| `egress.backfill_max_window`                         | `HUB_REGISTRY`     | `604800`                           | hub          | [Account](./hub-settings.md#egressbackfill_max_window)                        |
| `egress.batch_limit`                                 | `HUB_REGISTRY`     | `5000`                             | hub          | [Account](./hub-settings.md#egressbatch_limit)                                |
| `egress.datasets`                                    | `HUB_REGISTRY`     | `["steps","invocations","events"]` | hub          | [Account](./hub-settings.md#egressdatasets)                                   |
| `egress.extractor_versions`                          | `HUB_REGISTRY`     | `"current"`                        | hub          | [Account](./hub-settings.md#egressextractor_versions)                         |
| `egress.max_rows_per_file`                           | `HUB_REGISTRY`     | `100000`                           | hub          | [Account](./hub-settings.md#egressmax_rows_per_file)                          |
| `egress.min_free_bytes`                              | `HUB_REGISTRY`     | `1073741824`                       | hub          | [Account](./hub-settings.md#egressmin_free_bytes)                             |
| `egress.settle_seconds`                              | `HUB_REGISTRY`     | `300`                              | hub          | [Account](./hub-settings.md#egresssettle_seconds)                             |
| `egress.sweep_seconds`                               | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#egresssweep_seconds)                              |
| `node_defaults.bounce_cap`                           | `HUB_REGISTRY`     | `5`                                | hub          | [Account](./hub-settings.md#node_defaultsbounce_cap)                          |
| `node_defaults.ci_reruns`                            | `HUB_REGISTRY`     | `1`                                | hub          | [Account](./hub-settings.md#node_defaultsci_reruns)                           |
| `node_defaults.park_poll_floor_seconds`              | `HUB_REGISTRY`     | `120`                              | hub          | [Account](./hub-settings.md#node_defaultspark_poll_floor_seconds)             |
| `node_defaults.poll_interval_seconds`                | `HUB_REGISTRY`     | `30`                               | hub          | [Account](./hub-settings.md#node_defaultspoll_interval_seconds)               |
| `node_defaults.poll_timeout_seconds`                 | `HUB_REGISTRY`     | `10800`                            | hub          | [Account](./hub-settings.md#node_defaultspoll_timeout_seconds)                |
| `node_defaults.stuck_after`                          | `HUB_REGISTRY`     | `3`                                | hub          | [Account](./hub-settings.md#node_defaultsstuck_after)                         |
| `produces_mode`                                      | `HUB_REGISTRY`     | `"warn"`                           | hub          | [Account](./hub-settings.md#produces_mode)                                    |
| `route_token_mode`                                   | `HUB_REGISTRY`     | `"warn"`                           | hub          | [Account](./hub-settings.md#route_token_mode)                                 |
| `runner_offline_after_seconds`                       | `HUB_REGISTRY`     | `300`                              | hub          | [Account](./hub-settings.md#runner_offline_after_seconds)                     |
| `runner_usage_stale_after_seconds`                   | `HUB_REGISTRY`     | `900`                              | hub          | [Account](./hub-settings.md#runner_usage_stale_after_seconds)                 |
| `tracing.batch_limit`                                | `HUB_REGISTRY`     | `200`                              | hub          | [Account](./hub-settings.md#tracingbatch_limit)                               |
| `tracing.max_lag_seconds`                            | `HUB_REGISTRY`     | `86400`                            | hub          | [Account](./hub-settings.md#tracingmax_lag_seconds)                           |
| `tracing.replay_max_window`                          | `HUB_REGISTRY`     | `604800`                           | hub          | [Account](./hub-settings.md#tracingreplay_max_window)                         |
| `tracing.settle_seconds`                             | `HUB_REGISTRY`     | `300`                              | hub          | [Account](./hub-settings.md#tracingsettle_seconds)                            |
| `tracing.sweep_seconds`                              | `HUB_REGISTRY`     | `60`                               | hub          | [Account](./hub-settings.md#tracingsweep_seconds)                             |
| `transcripts.chunk_budget_max_bytes`                 | `HUB_REGISTRY`     | `67108864`                         | hub          | [Account](./hub-settings.md#transcriptschunk_budget_max_bytes)                |
| `transcripts.record_max_bytes`                       | `HUB_REGISTRY`     | `10485760`                         | hub          | [Account](./hub-settings.md#transcriptsrecord_max_bytes)                      |
| `transcripts.runner_daily_rate_max_bytes`            | `HUB_REGISTRY`     | `2147483648`                       | hub          | [Account](./hub-settings.md#transcriptsrunner_daily_rate_max_bytes)           |
| `auth.session_seconds`                               | `HOST_REGISTRY`    | `28800`                            | host         | [Account](./runner-settings.md#authsession_seconds)                           |
| `runner[].agents`                                    | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runneragents)                                  |
| `runner[].claude_code.binary`                        | `HOST_REGISTRY`    | `"claude"`                         | harness      | [Account](./runner-settings.md#runnerclaude_codebinary)                       |
| `runner[].claude_code.default_model`                 | `HOST_REGISTRY`    | `"claude-opus-5"`                  | harness      | [Account](./runner-settings.md#runnerclaude_codedefault_model)                |
| `runner[].claude_code.enabled`                       | `HOST_REGISTRY`    | `true`                             | harness      | [Account](./runner-settings.md#runnerclaude_codeenabled)                      |
| `runner[].claude_code.transcript.context_tail_bytes` | `HOST_REGISTRY`    | `1048576`                          | harness      | [Account](./runner-settings.md#runnerclaude_codetranscriptcontext_tail_bytes) |
| `runner[].claude_code.transcript.max_batch_bytes`    | `HOST_REGISTRY`    | `8388608`                          | harness      | [Account](./runner-settings.md#runnerclaude_codetranscriptmax_batch_bytes)    |
| `runner[].claude_code.transcript.max_file_bytes`     | `HOST_REGISTRY`    | `67108864`                         | harness      | [Account](./runner-settings.md#runnerclaude_codetranscriptmax_file_bytes)     |
| `runner[].context.sample_interval_seconds`           | `HOST_REGISTRY`    | `60`                               | runner       | [Account](./runner-settings.md#runnercontextsample_interval_seconds)          |
| `runner[].context.warn_tokens`                       | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnercontextwarn_tokens)                      |
| `runner[].cost.chunk_cap_usd`                        | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnercostchunk_cap_usd)                       |
| `runner[].cost.runner_ceiling_usd`                   | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnercostrunner_ceiling_usd)                  |
| `runner[].cost.window_hours`                         | `HOST_REGISTRY`    | `24.0`                             | runner       | [Account](./runner-settings.md#runnercostwindow_hours)                        |
| `runner[].effort.aliases`                            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnereffortaliases)                           |
| `runner[].gates`                                     | `HOST_REGISTRY`    | `[]`                               | runner       | [Account](./runner-settings.md#runnergates)                                   |
| `runner[].harness.autonomy`                          | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runnerharnessautonomy)                         |
| `runner[].harness.config_dir`                        | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runnerharnessconfig_dir)                       |
| `runner[].harness.identity_timeout_seconds`          | `HOST_REGISTRY`    | `60.0`                             | harness      | [Account](./runner-settings.md#runnerharnessidentity_timeout_seconds)         |
| `runner[].judgement.check_output_chars`              | `HOST_REGISTRY`    | `4000`                             | runner       | [Account](./runner-settings.md#runnerjudgementcheck_output_chars)             |
| `runner[].judgement.verdict_stale_after_seconds`     | `HOST_REGISTRY`    | `900`                              | runner       | [Account](./runner-settings.md#runnerjudgementverdict_stale_after_seconds)    |
| `runner[].mark.emoji`                                | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnermarkemoji)                               |
| `runner[].mark.icon_file`                            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnermarkicon_file)                           |
| `runner[].models.aliases`                            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnermodelsaliases)                           |
| `runner[].models.supported`                          | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnermodelssupported)                         |
| `runner[].name`                                      | `HOST_REGISTRY`    | `required`                         | runner       | [Account](./runner-settings.md#runnername)                                    |
| `runner[].opencode.auth_path`                        | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runneropencodeauth_path)                       |
| `runner[].opencode.binary`                           | `HOST_REGISTRY`    | `"opencode"`                       | harness      | [Account](./runner-settings.md#runneropencodebinary)                          |
| `runner[].opencode.effort.aliases`                   | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runneropencodeeffortaliases)                   |
| `runner[].opencode.enabled`                          | `HOST_REGISTRY`    | `true`                             | harness      | [Account](./runner-settings.md#runneropencodeenabled)                         |
| `runner[].opencode.models.aliases`                   | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runneropencodemodelsaliases)                   |
| `runner[].opencode.models.supported`                 | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runneropencodemodelssupported)                 |
| `runner[].opencode.worker_config_path`               | `HOST_REGISTRY`    | `null`                             | harness      | [Account](./runner-settings.md#runneropencodeworker_config_path)              |
| `runner[].overload.attempts`                         | `HOST_REGISTRY`    | `5`                                | runner       | [Account](./runner-settings.md#runneroverloadattempts)                        |
| `runner[].overload.backoff_base_seconds`             | `HOST_REGISTRY`    | `60`                               | runner       | [Account](./runner-settings.md#runneroverloadbackoff_base_seconds)            |
| `runner[].overload.backoff_cap_seconds`              | `HOST_REGISTRY`    | `900`                              | runner       | [Account](./runner-settings.md#runneroverloadbackoff_cap_seconds)             |
| `runner[].projects[].project`                        | `HOST_REGISTRY`    | `required`                         | runner       | [Account](./runner-settings.md#runnerprojectsproject)                         |
| `runner[].projects[].workspace`                      | `HOST_REGISTRY`    | `required`                         | runner       | [Account](./runner-settings.md#runnerprojectsworkspace)                       |
| `runner[].queue.strict`                              | `HOST_REGISTRY`    | `false`                            | runner       | [Account](./runner-settings.md#runnerqueuestrict)                             |
| `runner[].runner_prompt`                             | `HOST_REGISTRY`    | `""`                               | runner       | [Account](./runner-settings.md#runnerrunner_prompt)                           |
| `runner[].runner_prompt_file`                        | `HOST_REGISTRY`    | `""`                               | runner       | [Account](./runner-settings.md#runnerrunner_prompt_file)                      |
| `runner[].subscription`                              | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnersubscription)                            |
| `runner[].throttle.budget.usd`                       | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottlebudgetusd)                       |
| `runner[].throttle.budget.window_hours`              | `HOST_REGISTRY`    | `24.0`                             | runner       | [Account](./runner-settings.md#runnerthrottlebudgetwindow_hours)              |
| `runner[].throttle.on_decline`                       | `HOST_REGISTRY`    | `"hold"`                           | runner       | [Account](./runner-settings.md#runnerthrottleon_decline)                      |
| `runner[].throttle.on_usage_limit`                   | `HOST_REGISTRY`    | `"hold"`                           | runner       | [Account](./runner-settings.md#runnerthrottleon_usage_limit)                  |
| `runner[].throttle.pace.lead_pct`                    | `HOST_REGISTRY`    | `5.0`                              | runner       | [Account](./runner-settings.md#runnerthrottlepacelead_pct)                    |
| `runner[].throttle.pace.taper[].from_pct`            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottlepacetaperfrom_pct)               |
| `runner[].throttle.pace.taper[].lead_pct`            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottlepacetaperlead_pct)               |
| `runner[].throttle.pace.window`                      | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottlepacewindow)                      |
| `runner[].throttle.schedule.days`                    | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottlescheduledays)                    |
| `runner[].throttle.schedule.hours`                   | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottleschedulehours)                   |
| `runner[].throttle.utilization.below_pct`            | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottleutilizationbelow_pct)            |
| `runner[].throttle.utilization.windows`              | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerthrottleutilizationwindows)              |
| `runner[].transcripts_root`                          | `HOST_REGISTRY`    | `""`                               | runner       | [Account](./runner-settings.md#runnertranscripts_root)                        |
| `runner[].worker.env`                                | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerworkerenv)                               |
| `runner[].worker.env_file`                           | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnerworkerenv_file)                          |
| `runner[].worker.env_passthrough`                    | `HOST_REGISTRY`    | `[]`                               | runner       | [Account](./runner-settings.md#runnerworkerenv_passthrough)                   |
| `runner[].worker.path_prepend`                       | `HOST_REGISTRY`    | `[]`                               | runner       | [Account](./runner-settings.md#runnerworkerpath_prepend)                      |
| `runner[].worker.shell`                              | `HOST_REGISTRY`    | `"/bin/bash"`                      | runner       | [Account](./runner-settings.md#runnerworkershell)                             |
| `runner[].node_defaults.retries_max`                 | `HOST_REGISTRY`    | `2`                                | runner       | [Account](./runner-settings.md#runnernode_defaultsretries_max)                |
| `runner[].node_defaults.checks_timeout_seconds`      | `HOST_REGISTRY`    | `600`                              | runner       | [Account](./runner-settings.md#runnernode_defaultschecks_timeout_seconds)     |
| `runner[].node_defaults.time_limit_seconds`          | `HOST_REGISTRY`    | `null`                             | runner       | [Account](./runner-settings.md#runnernode_defaultstime_limit_seconds)         |
| `runner[].node_defaults.nudges`                      | `HOST_REGISTRY`    | `1`                                | runner       | [Account](./runner-settings.md#runnernode_defaultsnudges)                     |
| `subscription[].assumed_reset_seconds`               | `HOST_REGISTRY`    | `1800`                             | subscription | [Account](./runner-settings.md#subscriptionassumed_reset_seconds)             |
| `subscription[].credentials_path`                    | `HOST_REGISTRY`    | `null`                             | subscription | [Account](./runner-settings.md#subscriptioncredentials_path)                  |
| `subscription[].name`                                | `HOST_REGISTRY`    | `required`                         | subscription | [Account](./runner-settings.md#subscriptionname)                              |
| `subscription[].sample_interval_seconds`             | `HOST_REGISTRY`    | `300`                              | subscription | [Account](./runner-settings.md#subscriptionsample_interval_seconds)           |
| `subscription[].unconfirmed_grace_seconds`           | `HOST_REGISTRY`    | `3600`                             | subscription | [Account](./runner-settings.md#subscriptionunconfirmed_grace_seconds)         |
| `subscription[].usage_api_base`                      | `HOST_REGISTRY`    | `null`                             | subscription | [Account](./runner-settings.md#subscriptionusage_api_base)                    |
| `hub_timeout_seconds`                                | `HOST_REGISTRY`    | `30.0`                             | host         | [Account](./runner-settings.md#hub_timeout_seconds)                           |
| `mark.emoji`                                         | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#markemoji)                                     |
| `mark.icon_file`                                     | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#markicon_file)                                 |
| `retention.credential_renewal_days`                  | `HOST_REGISTRY`    | `1`                                | host         | [Account](./runner-settings.md#retentioncredential_renewal_days)              |
| `retention.execution_observation_days`               | `HOST_REGISTRY`    | `1`                                | host         | [Account](./runner-settings.md#retentionexecution_observation_days)           |
| `retention.heartbeat_days`                           | `HOST_REGISTRY`    | `1`                                | host         | [Account](./runner-settings.md#retentionheartbeat_days)                       |
| `retention.outbound_days`                            | `HOST_REGISTRY`    | `7`                                | host         | [Account](./runner-settings.md#retentionoutbound_days)                        |
| `retention.usage_sample_days`                        | `HOST_REGISTRY`    | `1`                                | host         | [Account](./runner-settings.md#retentionusage_sample_days)                    |
| `shutdown_drain_seconds`                             | `HOST_REGISTRY`    | `60.0`                             | host         | [Account](./runner-settings.md#shutdown_drain_seconds)                        |
| `tick_seconds`                                       | `HOST_REGISTRY`    | `30.0`                             | host         | [Account](./runner-settings.md#tick_seconds)                                  |
| `tools.env_passthrough`                              | `HOST_REGISTRY`    | `[]`                               | host         | [Account](./runner-settings.md#toolsenv_passthrough)                          |
| `tools.path_prepend`                                 | `HOST_REGISTRY`    | `[]`                               | host         | [Account](./runner-settings.md#toolspath_prepend)                             |
| `tracing.batch_limit`                                | `HOST_REGISTRY`    | `200`                              | host         | [Account](./runner-settings.md#tracingbatch_limit)                            |
| `tracing.harness_telemetry`                          | `HOST_REGISTRY`    | `false`                            | host         | [Account](./runner-settings.md#tracingharness_telemetry)                      |
| `tracing.max_lag_seconds`                            | `HOST_REGISTRY`    | `86400`                            | host         | [Account](./runner-settings.md#tracingmax_lag_seconds)                        |
| `tracing.replay_max_window`                          | `HOST_REGISTRY`    | `604800`                           | host         | [Account](./runner-settings.md#tracingreplay_max_window)                      |
| `tracing.settle_seconds`                             | `HOST_REGISTRY`    | `300`                              | host         | [Account](./runner-settings.md#tracingsettle_seconds)                         |
| `tracing.sweep_seconds`                              | `HOST_REGISTRY`    | `60`                               | host         | [Account](./runner-settings.md#tracingsweep_seconds)                          |
| `tracing.worker_program_services`                    | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#tracingworker_program_services)                |
| `tracing.worker_programs`                            | `HOST_REGISTRY`    | `false`                            | host         | [Account](./runner-settings.md#tracingworker_programs)                        |
| `transcripts.chunk_max_bytes`                        | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#transcriptschunk_max_bytes)                    |
| `transcripts.record_max_bytes`                       | `HOST_REGISTRY`    | `null`                             | host         | [Account](./runner-settings.md#transcriptsrecord_max_bytes)                   |
| `transcripts.ship`                                   | `HOST_REGISTRY`    | `false`                            | host         | [Account](./runner-settings.md#transcriptsship)                               |
| `worker_stdout.retention_days`                       | `HOST_REGISTRY`    | `14`                               | host         | [Account](./runner-settings.md#worker_stdoutretention_days)                   |
| `workers.hung_after_seconds`                         | `HOST_REGISTRY`    | `3600`                             | host         | [Account](./runner-settings.md#workershung_after_seconds)                     |
| `workers.no_progress_after_seconds`                  | `HOST_REGISTRY`    | `900`                              | host         | [Account](./runner-settings.md#workersno_progress_after_seconds)              |
| `workspace[].base_branch`                            | `HOST_REGISTRY`    | `"main"`                           | workspace    | [Account](./runner-settings.md#workspacebase_branch)                          |
| `workspace[].envs`                                   | `HOST_REGISTRY`    | `["e1"]`                           | workspace    | [Account](./runner-settings.md#workspaceenvs)                                 |
| `workspace[].git_timeout_seconds`                    | `HOST_REGISTRY`    | `null`                             | workspace    | [Account](./runner-settings.md#workspacegit_timeout_seconds)                  |
| `workspace[].max_environments`                       | `HOST_REGISTRY`    | `10`                               | workspace    | [Account](./runner-settings.md#workspacemax_environments)                     |
| `workspace[].prompt`                                 | `HOST_REGISTRY`    | `""`                               | workspace    | [Account](./runner-settings.md#workspaceprompt)                               |
| `workspace[].prompt_file`                            | `HOST_REGISTRY`    | `""`                               | workspace    | [Account](./runner-settings.md#workspaceprompt_file)                          |
| `workspace[].prompt_package`                         | `HOST_REGISTRY`    | `""`                               | workspace    | [Account](./runner-settings.md#workspaceprompt_package)                       |
| `workspace[].provider`                               | `HOST_REGISTRY`    | `"winter"`                         | workspace    | [Account](./runner-settings.md#workspaceprovider)                             |
| `workspace[].repo[].name`                            | `HOST_REGISTRY`    | `required`                         | workspace    | [Account](./runner-settings.md#workspacereponame)                             |
| `workspace[].repo[].url`                             | `HOST_REGISTRY`    | `required`                         | workspace    | [Account](./runner-settings.md#workspacerepourl)                              |
| `workspace[].root`                                   | `HOST_REGISTRY`    | `""`                               | workspace    | [Account](./runner-settings.md#workspaceroot)                                 |
| `workspace[].winter_timeout_seconds`                 | `HOST_REGISTRY`    | `120.0`                            | workspace    | [Account](./runner-settings.md#workspacewinter_timeout_seconds)               |
| `bounce_cap`                                         | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#bounce_cap)                                    |
| `ci_reruns`                                          | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#ci_reruns)                                     |
| `poll_interval`                                      | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#poll_interval)                                 |
| `poll_timeout`                                       | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#poll_timeout)                                  |
| `stuck_after`                                        | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#stuck_after)                                   |
| `park_poll_floor_seconds`                            | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#park_poll_floor_seconds)                       |
| `action_timeout_seconds`                             | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#action_timeout_seconds)                        |
| `retries.max`                                        | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#retriesmax)                                    |
| `nudges`                                             | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#nudges)                                        |
| `checks_timeout`                                     | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#checks_timeout)                                |
| `time_limit_seconds`                                 | `NodeDoc`          | `null`                             | graph node   | [Account](./graph-node-keys.md#time_limit_seconds)                            |
| `park_timeout_hours`                                 | `RepositoryFields` | `null`                             | repository   | [Account](./repositories.md#park_timeout_hours)                               |
| `no_ci_grace_seconds`                                | `RepositoryFields` | `null`                             | repository   | [Account](./repositories.md#no_ci_grace_seconds)                              |
| `rate_reserve_watching_pct`                          | `ForgeFields`      | `null`                             | forge        | [Account](./forges.md#rate_reserve_watching_pct)                              |
| `rate_reserve_sweeping_pct`                          | `ForgeFields`      | `null`                             | forge        | [Account](./forges.md#rate_reserve_sweeping_pct)                              |
| `held_for_seconds`                                   | `WorkSourceFields` | `null`                             | work source  | [Account](./work-sources.md#held_for_seconds)                                 |
| `timeout_seconds`                                    | `WorkSourceFields` | `null`                             | work source  | [Account](./work-sources.md#timeout_seconds)                                  |
| `attempt_timeout_seconds`                            | `ForgeFields`      | `null`                             | forge        | [Account](./forges.md#attempt_timeout_seconds)                                |
| `retry_delays_seconds`                               | `ForgeFields`      | `null`                             | forge        | [Account](./forges.md#retry_delays_seconds)                                   |

## Pairs

| First                                                                                               | Second                                                                                                    | Rule                                                                                           |
| --------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| [Hub `transcripts.record_max_bytes`](./hub-settings.md#transcriptsrecord_max_bytes)                 | [Host `transcripts.record_max_bytes`](./runner-settings.md#transcriptsrecord_max_bytes)                   | The hub cap must be at least the runner cap, so the hub accepts every record the runner sends. |
| [Forge `rate_reserve_watching_pct`](./forges.md#rate_reserve_watching_pct)                          | [Forge `rate_reserve_sweeping_pct`](./forges.md#rate_reserve_sweeping_pct)                                | In force, the share held from sweeping is at least the share held from watching.               |
| [`runner[].overload.backoff_base_seconds`](./runner-settings.md#runneroverloadbackoff_base_seconds) | [`runner[].overload.backoff_cap_seconds`](./runner-settings.md#runneroverloadbackoff_cap_seconds)         | The cap is at least the base.                                                                  |
| [Node `time_limit_seconds`](./graph-node-keys.md#time_limit_seconds)                                | [`runner[].node_defaults.time_limit_seconds`](./runner-settings.md#runnernode_defaultstime_limit_seconds) | The node key wins; the runner setting applies only where the node omits it.                    |
| [Hub `runner_usage_stale_after_seconds`](./hub-settings.md#runner_usage_stale_after_seconds)        | [`subscription[].sample_interval_seconds`](./runner-settings.md#subscriptionsample_interval_seconds)      | The runner samples usage more often than the hub calls a reading stale.                        |
| [Hub `runner_offline_after_seconds`](./hub-settings.md#runner_offline_after_seconds)                | [Host `tick_seconds`](./runner-settings.md#tick_seconds)                                                  | The runner checks in more often than the hub calls it offline; neither daemon checks the pair. |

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
- Other call timeouts: other hub calls, pre-claim `WORKTREE_GIT_TIMEOUT`, sign-in, subscription and harness calls, and
  the forge calls that neither a repository's adapter nor a work source sends, such as token checks.
- Caches and memo windows: forge repository and token checks, OpenAI renewal lead and harness health refresh.
- Other small values: page and cache sizes, display limits, transcript shrinking, worker checks, failed-pass waits, CLI
  timeouts, selftest and compatibility tooling.
