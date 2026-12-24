---
kind: fixed
surfaces: [http-api, wire, cli, board]
---

A chunk landed on some but not all of its repositories now reads **partly landed** on the board, and
`winter hub chunk
list` and `chunk get` show its hub-derived count such as `landed 2 of 3` (`landed_count`,
`landing_total` and `no_code_repos` on every chunk view), while `landed` keeps meaning any repository landed. Its place
lines no longer read `awaiting-merge` for a repository already landed or resolved as needing no code. Once done or
stopped it sorts with the finished chunks as `ended, landed 1 of 2`, and `chunk list` marks it ended.
