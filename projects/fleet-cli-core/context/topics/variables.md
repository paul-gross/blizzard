---
title: Environment variables
when_to_read: When setting an environment variable for this client, or finding which one changed its behavior
---

# Environment variables

Every variable either client reads, what it changes, and what applies when it is unset. A command-line option always
wins over its variable.

## Hub client

| Variable               | Effect                                                                              | When unset                            |
| ---------------------- | ----------------------------------------------------------------------------------- | ------------------------------------- |
| `WH_URL`               | The hub every command calls, as `--hub-url` does                                    | The default `--hub-url` shows         |
| `WH_TENANT`            | The tenant to act in, as `--tenant` does                                            | The one tenant you are in             |
| `WH_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent               | Failed sends are silent               |
| `WH_TRACE_SEND_CAP_MS` | How long, in milliseconds, a trace sent through a runner may take                   | 100                                   |
| `BROWSER`              | The program the sign-in command opens its link with                                 | The system's default                  |
| `XDG_STATE_HOME`       | Where the sign-in state file is kept, outside macOS, when it is absolute            | `.local/state` under `HOME`           |
| `XDG_CONFIG_HOME`      | Where sign-in files from older clients are still read, outside macOS, when absolute | `.config` under `HOME`                |
| `HOME`                 | The base of the two directories above, when it is absolute                          | Only an absolute XDG directory counts |

## Runner client

| Variable               | Effect                                                                                                                               | When unset                        |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------- |
| `WR_URL`               | The runner's local API over TCP, as `--runner-url` does; ignored beside `--dir`, or beside a directory argument when `WR_DIR` is set | The socket in the directory       |
| `WR_DIR`               | The runner's instance directory, as `--dir` does                                                                                     | The current directory             |
| `WR_HOST_TOKEN`        | Lets `add` go ahead when the host file holds no host token; the client does not send it                                              | `add` needs the host file's token |
| `WR_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent                                                                | Failed sends are silent           |
| `WR_TRACE_SEND_CAP_MS` | How long, in milliseconds, a trace sent through a runner may take                                                                    | 100                               |

## Set for a fleet worker

The runner sets these in a leased session. When a variable and its deprecated name are both set and differ, a command
that reads it refuses.

| Variable          | Effect                                                                             |
| ----------------- | ---------------------------------------------------------------------------------- |
| `WR_WORKER_URL`   | The runner endpoint worker commands call; while set, no span is exported over OTLP |
| `WR_LEASE_ID`     | The lease a worker command acts under; worker spans carry it                       |
| `WR_LEASE_TOKEN`  | The secret sent with each worker call and worker span to prove the lease           |
| `WR_CHUNK_ID`     | The chunk worker spans name                                                        |
| `WR_ELICITATION`  | While set, `session-end` records nothing                                           |
| `WR_TRACEPARENT`  | The trace a worker command's span joins; while set, no span is exported over OTLP  |
| `WR_SESSION_ID`   | Read only to refuse when its two spellings differ                                  |
| `WR_ENV_IDS`      | Read only to refuse when its two spellings differ                                  |
| `WR_ENV_WORKDIRS` | Read only to refuse when its two spellings differ                                  |
| `WR_TMPDIR`       | Read only to refuse when its two spellings differ                                  |
| `WR_ASK_CMD`      | Read only to refuse when its two spellings differ                                  |

## Tracing

Outside a worker session, a command exports its span over OTLP when an endpoint is set. In a worker session it sends the
span through its runner instead, and these variables are not read.

| Variable                             | Effect                                                  | When unset                 |
| ------------------------------------ | ------------------------------------------------------- | -------------------------- |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | The URL spans are posted to                             | The general endpoint below |
| `OTEL_EXPORTER_OTLP_ENDPOINT`        | The collector base URL; spans go to its `/v1/traces`    | No span is exported        |
| `OTEL_EXPORTER_OTLP_TRACES_HEADERS`  | Headers sent with each export, as `key=value,key=value` | The general headers below  |
| `OTEL_EXPORTER_OTLP_HEADERS`         | Headers sent with each export                           | None                       |
| `OTEL_SERVICE_NAME`                  | The service name spans carry                            | The next variable's name   |
| `OTEL_RESOURCE_ATTRIBUTES`           | Only its `service.name` is read, as the service name    | `blizzard-cli`             |
| `OTEL_TRACES_EXPORTER`               | `none` turns export off                                 | Export on                  |
| `OTEL_SDK_DISABLED`                  | `true` turns export off                                 | Export on                  |

## Set by the launcher

| Variable            | Effect                                                               |
| ------------------- | -------------------------------------------------------------------- |
| `WINTER_INVOKED_AS` | The words the client was invoked by, which its help and errors print |

## Deprecated names

Note: each of these older names is still read in place of its current one, and is removed in 0.9. Where both are read
and they disagree, the client refuses and names the two variables.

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
