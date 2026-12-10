---
kind: removed
surfaces: [http-api, wire]
breaking: true
breaks:
  - ConfigApplyResponse.warnings
retires: deprecate-forge-warnings
upgrade-guide: config-apply-warnings-removed
---

The response of `POST /api/config/apply` no longer carries `warnings`, which was always empty.

## Upgrade

Stop reading `warnings` from an apply response. The old secret fields an apply resolves are still noted by the
`Deprecation` response header and the `config-old-field-used` events.
