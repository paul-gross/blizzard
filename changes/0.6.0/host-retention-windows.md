---
kind: added
surfaces: [config]
---

Adds the host settings `retention.outbound_days` (default 7), `retention.heartbeat_days`,
`retention.execution_observation_days`, `retention.usage_sample_days` and `retention.credential_renewal_days` (each
default 1): how many days the runner keeps acknowledged outbound results, superseded heartbeats, execution observations,
external usage samples and credential renewal claims before its periodic sweep prunes them. Each is a live setting the
next sweep reads. Each store's keep rules still hold at any window. `workers.hung_after_seconds` is now bounded by
`retention.heartbeat_days` rather than a fixed day: a host file or settings write that puts the heartbeat window at or
below the hung cutoff is refused, naming both keys.
