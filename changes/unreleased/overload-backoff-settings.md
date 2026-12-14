---
kind: added
surfaces: [config]
---

A runner has three new live settings for its wait after a provider reports overload: `overload.backoff_base_seconds`
(default 60), the first wait, which doubles with each overload in a row; `overload.backoff_cap_seconds` (default 900),
the longest wait; and `overload.attempts` (default 5), the overload in a row that stops waiting. A runner refuses a cap
below the base.
