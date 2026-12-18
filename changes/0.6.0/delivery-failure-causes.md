---
kind: changed
surfaces: [http-api, cli]
---

Every delivery attempt that returns a chunk to an agent now records its own `delivery-findings`, and each repository
that did not land names one cause, such as `checks-pending`, `branch-rule/linear-history` or `method-refused`, with the
forge's answer. A merge refused by a linear-history, signature or unrecognised protection rule, or by every allowed
merge method, now bounces the chunk at once instead of waiting out the poll timeout or escalating
`merge-method-refused`; a review or required-check refusal still waits. A poll timeout says how long it waited and which
checks were still unfinished.
