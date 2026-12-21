---
kind: deprecated
surfaces: [http-api, cli]
removes-in: "0.9"
---

A leased worker's identity now travels under Winter names. The runner hands each worker both spellings of every identity
variable, with the same values and one trace parent, and `winter runner`, both native clients and the OpenCode plugin
read either. When both spellings of one variable are set and differ, a worker command refuses before any request, naming
the two variables and never a value. Clients send `X-Winter-Lease-Token` and `X-Winter-Tenant`; the hub and the runner
accept either spelling of each, and refuse a request whose two spellings disagree. A refused lease still ends the call.
The Blizzard spellings keep working until they are removed.

## Upgrade

Switch any script, hook or plugin that reads a worker variable or sends one of these headers to its Winter name:

| Deprecated                | Winter                 |
| ------------------------- | ---------------------- |
| `BLIZZARD_RUNNER_URL`     | `WR_WORKER_URL`        |
| `BLIZZARD_LEASE_ID`       | `WR_LEASE_ID`          |
| `BLIZZARD_LEASE_TOKEN`    | `WR_LEASE_TOKEN`       |
| `BLIZZARD_SESSION_ID`     | `WR_SESSION_ID`        |
| `BLIZZARD_CHUNK_ID`       | `WR_CHUNK_ID`          |
| `BLIZZARD_ENV_IDS`        | `WR_ENV_IDS`           |
| `BLIZZARD_ENV_WORKDIRS`   | `WR_ENV_WORKDIRS`      |
| `BLIZZARD_TMPDIR`         | `WR_TMPDIR`            |
| `BLIZZARD_ELICITATION`    | `WR_ELICITATION`       |
| `BLIZZARD_RUNNER_ASK_CMD` | `WR_ASK_CMD`           |
| `BLIZZARD_TRACEPARENT`    | `WR_TRACEPARENT`       |
| `X-Blizzard-Lease-Token`  | `X-Winter-Lease-Token` |
| `X-Blizzard-Tenant`       | `X-Winter-Tenant`      |

`WR_WORKER_URL` marks a leased worker and is distinct from an operator's `WR_URL`. A worker-only value in
`[worker] env_file` may name neither spelling of an identity variable.
