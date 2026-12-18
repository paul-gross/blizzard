---
kind: removed
surfaces: [config, cli]
retires: deprecate-runner-hub-token-files
breaking: true
breaks:
  - BZ_HUB_TOKEN_<NAME>
  - "[hub_tokens]"
  - the BZ_HUB_TOKEN_<NAME> lines of .env
  - blizzard runner init writing a runner's token to .env
---

A runner host reads a runner's hub token from its store alone. `BZ_HUB_TOKEN_<NAME>`, in the environment or in a host
directory's `.env`, is no longer read, and a host file that holds `[hub_tokens]` is refused at load, naming
`blizzard runner token set`. `blizzard runner init` seals the token the hub issues to each runner it adds in the host
store, as `blizzard runner add` does, and writes only the host's token to `.env`.

## Upgrade

Before upgrading, start each host once on 0.5, which seals every runner's token in its store, or set each runner's token
with `blizzard runner token set --runner <name>`. Then remove the host file's `[hub_tokens]` table, every
`BZ_HUB_TOKEN_<NAME>` variable, and the `BZ_HUB_TOKEN_<NAME>` lines of `.env`.

A host that skips this is refused at start while its host file holds `[hub_tokens]`, and halts each runner whose token
is not in its store, naming `blizzard runner token set`. A script that read the token `runner init` wrote to `.env`
finds none there.
