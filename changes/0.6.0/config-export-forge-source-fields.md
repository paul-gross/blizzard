---
kind: changed
surfaces: [http-api]
breaking: true
breaks:
  - ForgeEntry.rate_reserve_sweeping_pct
  - ForgeEntry.rate_reserve_watching_pct
  - WorkSourceEntryV3.held_for_seconds
  - WorkSourceEntryV3.timeout_seconds
---

In a version-3 configuration document, a forge entry gains `rate_reserve_watching_pct` and `rate_reserve_sweeping_pct`,
and a work-source entry gains `held_for_seconds` and `timeout_seconds`. Its schema forbids unknown properties, so
`GET /api/config/export` can now answer with properties a client validating against 0.5's schema refuses, a 0.5
`blizzard hub config export` included.

## Upgrade

Upgrade the `blizzard` CLI with the hub. Validate an exported configuration document against the upgraded hub's schema,
`GET /api/config/schema/{kind}`, or stop validating it with unknown properties forbidden.
