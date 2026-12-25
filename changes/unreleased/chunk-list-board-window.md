---
kind: changed
surfaces: [cli]
---

`winter hub chunk list` now lists what the board shows: every unfinished chunk, every chunk finished in the last 48
hours, and at least the 10 most recently finished. Older finished chunks are left out, and a list without `--json` ends
with a line on stderr saying so. `--all` lists every chunk as before, and `--project` narrows either list. The list is
read in pages of 100 chunks, so a hub holding thousands of chunks no longer times it out, and `winter hub status` reads
its chunks in the same pages.

## Upgrade

A script that reads `winter hub chunk list --json` and needs every chunk passes `--all`.
