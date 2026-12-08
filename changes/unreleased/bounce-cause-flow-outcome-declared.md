---
kind: changed
surfaces: [http-api]
---

A chunk's bounce `cause` and a flow record entry's `outcome` now declare their values as open vocabularies:
`BounceCause` (`conflict`, `failure`, `inherited-failure`, `poll-timeout`) and `FlowOutcome` (`landed`, `conflict`,
`failure`, `inherited-failure`, `pending`, `awaiting-merge`, `interrupted`, `cut-off`, `escalated`, `superseded`,
`stopped`, `restarted`, `completed`). The values on the wire do not change, and a stored value outside them is still
served as it was recorded.
