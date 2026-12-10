---
kind: removed
surfaces: [http-api]
breaking: true
breaks:
  - GET /api/config/schema/repositories x-blizzard-landing-policies
retires: deprecate-landing-policies-schema-key
---

The repositories JSON Schema no longer includes the `x-blizzard-landing-policies` extension.

## Upgrade

Change clients to read `GET /api/config/landing-policies` for policy needs and `ForgeDetail.landing_policies` for
whether a forge honours each policy.
