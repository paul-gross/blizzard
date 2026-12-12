---
kind: removed
surfaces: [http-api, cli]
breaking: true
breaks:
  - the --by option of the blizzard hub verbs, except blizzard hub finding supersede --by
  - the by, answered_by and resolved_by actor fields on hub requests
  - "hub chunk delete --by"
  - "hub chunk depend --by"
  - "hub chunk done --by"
  - "hub chunk pause --by"
  - "hub chunk release-dependency --by"
  - "hub chunk restart --by"
  - "hub chunk resume --by"
  - "hub chunk stop --by"
  - "hub decision resolve --by"
  - "hub question answer --by"
  - "hub routine enable --by"
  - "hub routine retire --by"
  - "hub runner pause --by"
  - "hub runner reinstate --by"
  - "hub runner resume --by"
  - "hub runner retire --by"
  - "hub runner revoke-token --by"
  - "hub runner-host adopt --by"
  - "hub runner-host release --by"
  - "hub runner-host retire --by"
  - "hub runner-host revoke-token --by"
  - "hub scope enable --by"
  - "hub scope retire --by"
retires: deprecate-request-actor-fields
upgrade-guide: request-actor-fields-removed
---

The `blizzard hub` verbs no longer accept `--by`, except `blizzard hub finding supersede --by`, which names the
absorbing finding. The hub requests no longer declare `by`, `answered_by` or `resolved_by`: a request that still sends
one gets the same answer as one that does not, and the hub records the signed-in caller either way.

## Upgrade

Remove `--by` from every `blizzard hub` script before upgrading the CLI; the option now fails with a usage error. A
client may stop sending `by`, `answered_by` and `resolved_by` at any time. The response fields that report who acted are
unchanged.
