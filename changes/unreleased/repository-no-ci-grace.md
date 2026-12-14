---
kind: added
surfaces: [http-api, config, cli, board]
---

A repository's `no_ci_grace_seconds` sets how long a commit whose checks read empty waits before delivery escalates
`missing-checks`; unset, it stays 600 seconds. Set it with `blizzard hub repo create` or `edit --no-ci-grace SECONDS`,
clear it with `--clear no-ci-grace` or `null`, and carry it in a configuration document through
`GET /api/config/export/full`; the escalation names the grace in force.
