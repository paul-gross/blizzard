---
kind: fixed
surfaces: [http-api, cli]
---

When a runner refuses a worker's `blizzard runner ask` or your `blizzard runner requeue` because it is recovering or
releasing the chunk's environment, the refusal now says so instead of mixing it up with other reasons.
