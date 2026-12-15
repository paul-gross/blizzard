---
kind: fixed
surfaces: [cli]
---

`blizzard hub login` keeps "the code, PKCE verifier, or redirect_uri did not match" for the hub's PKCE-mismatch refusal
only, and shows any other refusal of the login exchange, such as a disabled identity provider or an unavailable hub, in
the hub's own words. `blizzard runner status` names a refused gate-decisions read in its own words and problem type
(`gate decisions: unavailable — <words> (<type>)`) instead of `hub unreachable`, and its `--json` gives each
unavailable optional section its `type` and `message` beside its `status`. `hub status` and `hub runner list` now mark
a runner row alike.
