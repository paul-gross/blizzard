---
kind: added
surfaces: [config]
---

A runner has two new judgement settings: `runner[].judgement.verdict_stale_after_seconds` (default 900), how long a
verdict request may go from its first launch before it is relaunched or given up, and
`runner[].judgement.check_output_chars` (default 4000), how many trailing characters of a check's output the judge sees.
