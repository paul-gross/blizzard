---
kind: added
surfaces: [http-api, wire, board]
---

Shows cadences on the board. A cadence's view gains `next_moments`, its schedule's next five moments after the read,
earliest first; it is empty when the cadence has no schedule or is retired. The board's Gardening tab gains Cadences: a
list and a detail page for each cadence, where a cadence is edited, retired, and enabled and its chores are edited and
removed; cadences are created with `blizzard hub cadence create` and chores added with `blizzard hub cadence chore add`.
A routine's detail names the cadences that keep it.
