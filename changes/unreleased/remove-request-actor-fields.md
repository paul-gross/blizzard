---
kind: removed
surfaces: [http-api, cli]
breaking: true
breaks:
  - the --by option of the blizzard hub verbs, except blizzard hub finding supersede --by
  - the by, answered_by and resolved_by actor fields on hub requests
retires: deprecate-request-actor-fields
upgrade-guide: request-actor-fields-removed
---

The `blizzard hub` verbs no longer accept `--by`, except `blizzard hub finding supersede --by`, which names the
absorbing finding. The hub requests no longer declare `by`, `answered_by` or `resolved_by`: a request that still sends
one gets the same answer as one that does not, and the hub records the signed-in caller either way.

## Upgrade

Remove `--by` from every `blizzard hub` script before upgrading the CLI; the option now fails with a usage error. A
client may stop sending `by`, `answered_by` and `resolved_by` at any time. The response fields that report who acted
are unchanged.
