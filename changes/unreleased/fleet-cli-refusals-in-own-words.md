---
kind: fixed
surfaces: [cli]
---

`blizzard hub login` keeps "the code, PKCE verifier, or redirect_uri did not match" for the hub's PKCE-mismatch refusal
only, and shows any other refusal of the login exchange, such as a disabled identity provider or an unavailable hub, in
the hub's own words. `blizzard runner status` names a refused gate-decisions read in its own words and problem type
(`gate decisions: unavailable — <words> (<type>)`) instead of `hub unreachable`, and its `--json` gives each unavailable
optional section its `type` and `message` beside its `status`; a refused trace-status read shows as
`harness telemetry: unavailable — <words> (<type>)` instead of leaving the section out. An unreadable answer from a
runner is now named by its request, as one from the hub is: `<METHOD> /<path>: unreadable answer from the runner at

<address>`. `hub status` and `hub runner list` now mark
a runner row alike.
