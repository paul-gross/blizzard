---
title: Environment variables
when_to_read: When setting an environment variable for this client, or finding which one changed its behavior
---

# Environment variables

Every variable either client reads, what it changes, and what applies when it is unset. A command-line option wins over
its variable, except that with `WR_FLEET` and `WH_TOKEN` set a hub command refuses an option that names another hub or
tenant.

## Hub client

| Variable               | Effect                                                                                                                          | When unset                             |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------- |
| `WH_URL`               | The hub every command calls, as `--hub-url` does                                                                                | The default `--hub-url` shows          |
| `WH_TENANT`            | The tenant to act in, as `--tenant` does                                                                                        | The one tenant you are in              |
| `WH_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent                                                           | Failed sends are silent                |
| `WH_TRACE_SEND_CAP_MS` | No effect on what is sent, since no hub command sends a trace through a runner; it is still checked against its deprecated name | None                                   |
| `WR_FLEET`             | Any value marks a session the fleet launched: hub commands never read a saved sign-in, and `login` and `logout` refuse          | Your saved sign-in for the hub is sent |
| `WH_SENTINEL`          | Even empty, marks a fleet session that cannot use local files, saved sign-ins, context or target overrides                      | Ordinary fleet or personal access      |
| `WH_CALL_ID`           | In a sentinel session, identifies the tool call on every hub request; ignored otherwise                                          | Sentinel requests fail locally         |
| `WH_TOKEN`             | With `WR_FLEET` or `WH_SENTINEL`, the one credential sent, only to `WH_URL` and in `WH_TENANT`; ignored otherwise                | A fleet session sends no credential    |
| `BROWSER`              | The program the sign-in command opens its link with                                                                             | The system's default                   |
| `XDG_STATE_HOME`       | Where the sign-in state file is kept, outside macOS, when it is absolute                                                        | `.local/state` under `HOME`            |
| `XDG_CONFIG_HOME`      | Where sign-in files from older clients are still read, outside macOS, when absolute                                             | `.config` under `HOME`                 |
| `HOME`                 | The base of the two directories above, when it is absolute                                                                      | Only an absolute XDG directory counts  |

## Runner client

| Variable               | Effect                                                                                                                                             | When unset                                                     |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| `WR_URL`               | The runner's local API over TCP, as `--runner-url` does, for commands that take `--runner-url`; ignored when `--dir` or `WR_DIR` names a directory | The socket in the directory                                    |
| `WR_DIR`               | The runner's instance directory, as `--dir` does                                                                                                   | The current directory                                          |
| `WR_HOST_TOKEN`        | Lets `add` go ahead when the host directory holds no host token; the client does not send it                                                       | `add` needs a token in the host file or the directory's `.env` |
| `WR_TRACE_DEBUG`       | Any value prints a line on standard error when a trace cannot be sent                                                                              | Failed sends are silent                                        |
| `WR_TRACE_SEND_CAP_MS` | How long, in milliseconds, a worker command's trace send to its runner may take                                                                    | 100                                                            |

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

A worker command (one marked `Worker:` or `Worker hook:`) sends its span to its runner, and only when `WR_WORKER_URL` is
set, `WR_TRACEPARENT` is sampled and, for most worker commands, `WR_LEASE_ID` is set; `heartbeat` sends none, nor does
`session-end` while `WR_ELICITATION` is set. A worker command never exports over OTLP. Any other command except
`context` and `help` exports its span over OTLP when an endpoint below is set, and sends nothing while `WR_WORKER_URL`
or `WR_TRACEPARENT` is set.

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

## Read by the system libraries

The clients never name these, but the libraries they use read them.

| Variable        | Effect                                                                                           |
| --------------- | ------------------------------------------------------------------------------------------------ |
| `SSL_CERT_FILE` | Outside macOS, a certificate bundle to trust for HTTPS instead of the system's own               |
| `SSL_CERT_DIR`  | Outside macOS, a directory of hashed certificates to trust for HTTPS instead of the system's own |
| `TZ`            | The time zone a time without `Z` or `+hh:mm`, as in `--since`, is read in                        |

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
