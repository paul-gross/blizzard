---
kind: removed
surfaces: [config]
retires: deprecate-runner-directories
breaking: true
breaks:
  - runners
  - runners/<name>
---

A host directory no longer has a `runners/<name>/`. `blizzard runner ingest` copies the path files a moved runner's
`[[runner]]` reads under `ingested/<runner-id>/` instead, keyed by the runner's hub-minted id, which an ingest keeps; a
runner ingested again keeps its relative layout there.

## Upgrade

Nothing needs moving. A `[[runner]]` that names a file under `runners/<name>/` keeps reading it there, and the directory
is backed up with the host directory while a `[[runner]]` points into it. Ingesting such a runner onto another host
copies those files under the destination's `ingested/<runner-id>/`.
