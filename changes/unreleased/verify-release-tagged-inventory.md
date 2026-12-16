---
kind: changed
surfaces: [cli]
---

`scripts/verify-release.sh <tag>` reads the tag's commit and root tree and, when it holds `fleet-cli-release.toml`,
requires every Fleet client archive with an exact `.sha256` sidecar, each attested by `release.yml` at that tag and
commit. It checks that `SHA256SUMS` lists every other file once, and with `RELEASE_LOOKUP_REPO` reads a moved repository
while still checking the original publisher's signatures.
