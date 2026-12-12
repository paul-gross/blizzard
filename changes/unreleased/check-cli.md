---
kind: added
surfaces: [cli, board]
---

Use `blizzard hub repo check` and `blizzard hub project check` to list, get, add, edit and remove named checks. Use
`--repo` on a project to manage link overrides. All verbs support `--json`, and writes accept `--if-match`. The
repository Overview now lists each check's slug, policy and command beneath the repository details. Project repository
cards list effective check names. Graph cards and details show `shell: lint, test` or the agent session, such as
`agent: resume`.
