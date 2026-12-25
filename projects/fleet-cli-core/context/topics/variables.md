---
title: Environment variables
when_to_read: When setting an environment variable for this client, or finding which one changed its behavior
---

# Environment variables

Every variable either client reads, what it changes, and what applies when it is unset. A command-line option always
wins over its variable. An empty value counts as unset.

## Hub client

| Variable               | Effect                                                                     | When unset                    |
| ---------------------- | -------------------------------------------------------------------------- | ----------------------------- |
| `WH_URL`               | The hub every command calls, as `--hub-url` does                           | The default `--hub-url` shows |
| `WH_TENANT`            | The tenant to act in, as `--tenant` does                                   | The one tenant you are in     |
| `WH_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent      | Failed sends are silent       |
| `WH_TRACE_SEND_CAP_MS` | How long, in milliseconds, a worker's trace send may take                  | 100                           |
| `BROWSER`              | The program the sign-in command opens its link with                        | The system's default          |
| `XDG_STATE_HOME`       | Where the sign-in state file is kept, outside macOS                        | `$HOME/.local/state`          |
| `XDG_CONFIG_HOME`      | Where sign-in files written by older clients are still read, outside macOS | `$HOME/.config`               |
| `HOME`                 | The base of the two directories above                                      | No sign-in state is kept      |

## Runner client

| Variable               | Effect                                                                | When unset                    |
| ---------------------- | --------------------------------------------------------------------- | ----------------------------- |
| `WR_URL`               | The runner's local API over TCP, as `--runner-url` does               | The socket in the directory   |
| `WR_DIR`               | The runner's instance directory, as `--dir` does                      | The current directory         |
| `WR_HOST_TOKEN`        | The host token `add` registers a runner at the hub with               | The token the host file holds |
| `WR_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent | Failed sends are silent       |
| `WR_TRACE_SEND_CAP_MS` | How long, in milliseconds, a worker's trace send may take             | 100                           |

## Set for a fleet worker

The runner sets these in a leased session; a worker command reads them, and refuses outside a lease.

| Variable          | Effect                                                         |
| ----------------- | -------------------------------------------------------------- |
| `WR_WORKER_URL`   | The runner's worker endpoint that worker commands call         |
| `WR_LEASE_ID`     | The lease the session works under                              |
| `WR_LEASE_TOKEN`  | The secret that proves the lease                               |
| `WR_SESSION_ID`   | The agent session's id                                         |
| `WR_CHUNK_ID`     | The chunk the lease belongs to                                 |
| `WR_ENV_IDS`      | The feature environments assigned to the lease                 |
| `WR_ENV_WORKDIRS` | Those environments' working directories                        |
| `WR_TMPDIR`       | The lease-private scratch directory                            |
| `WR_ELICITATION`  | Whether the session may ask a person directly                  |
| `WR_ASK_CMD`      | The command a session runs to ask a question                   |
| `WR_TRACEPARENT`  | The trace a worker command's span joins; it then never exports |

## Tracing

An operator command exports a span over OTLP when an endpoint is set; a worker command sends it through its runner
instead.

| Variable                             | Effect                                                  | When unset                 |
| ------------------------------------ | ------------------------------------------------------- | -------------------------- |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | The URL spans are posted to                             | The general endpoint below |
| `OTEL_EXPORTER_OTLP_ENDPOINT`        | The collector base URL; spans go to its `/v1/traces`    | No span is exported        |
| `OTEL_EXPORTER_OTLP_TRACES_HEADERS`  | Headers sent with each export, as `key=value,key=value` | The general headers below  |
| `OTEL_EXPORTER_OTLP_HEADERS`         | Headers sent with each export                           | None                       |
| `OTEL_SERVICE_NAME`                  | The service name spans carry                            | The client's own name      |
| `OTEL_RESOURCE_ATTRIBUTES`           | Further resource attributes, as `key=value,key=value`   | None                       |
| `OTEL_TRACES_EXPORTER`               | `none` turns export off                                 | Export on                  |
| `OTEL_SDK_DISABLED`                  | `true` turns export off                                 | Export on                  |

## Set by the launcher

| Variable            | Effect                                                               |
| ------------------- | -------------------------------------------------------------------- |
| `WINTER_INVOKED_AS` | The words the client was invoked by, which its help and errors print |

## Deprecated names

Note: each of these older names is still read in place of its current one, and is removed in 0.9. When both are set and
differ, the client refuses and names the two variables.

| Deprecated                   | Current                                           |
| ---------------------------- | ------------------------------------------------- |
| `BZ_HUB_URL`                 | `WH_URL`                                          |
| `BZ_HUB_TENANT`              | `WH_TENANT`                                       |
| `BZ_RUNNER_URL`              | `WR_URL`                                          |
| `BZ_RUNNER_DIR`              | `WR_DIR`                                          |
| `BZ_HOST_TOKEN`              | `WR_HOST_TOKEN`                                   |
| `BLIZZARD_TRACE_DEBUG`       | `WH_TRACE_DEBUG` and `WR_TRACE_DEBUG`             |
| `BLIZZARD_TRACE_SEND_CAP_MS` | `WH_TRACE_SEND_CAP_MS` and `WR_TRACE_SEND_CAP_MS` |
| `BLIZZARD_RUNNER_URL`        | `WR_WORKER_URL`                                   |
| `BLIZZARD_LEASE_ID`          | `WR_LEASE_ID`                                     |
| `BLIZZARD_LEASE_TOKEN`       | `WR_LEASE_TOKEN`                                  |
| `BLIZZARD_SESSION_ID`        | `WR_SESSION_ID`                                   |
| `BLIZZARD_CHUNK_ID`          | `WR_CHUNK_ID`                                     |
| `BLIZZARD_ENV_IDS`           | `WR_ENV_IDS`                                      |
| `BLIZZARD_ENV_WORKDIRS`      | `WR_ENV_WORKDIRS`                                 |
| `BLIZZARD_TMPDIR`            | `WR_TMPDIR`                                       |
| `BLIZZARD_ELICITATION`       | `WR_ELICITATION`                                  |
| `BLIZZARD_RUNNER_ASK_CMD`    | `WR_ASK_CMD`                                      |
| `BLIZZARD_TRACEPARENT`       | `WR_TRACEPARENT`                                  |
