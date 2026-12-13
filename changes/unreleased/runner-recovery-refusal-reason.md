---
kind: fixed
surfaces: [http-api, cli]
---

When a runner refuses a worker's `blizzard runner ask` or your `blizzard runner requeue` because it is recovering or
releasing the chunk's environment, the refusal now says so instead of mixing it up with other reasons. A takeover
refused because a shell cleanup of the chunk is unproven now says it is quarantined, not that a binding recovery is
pending.
