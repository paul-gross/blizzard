---
kind: changed
surfaces: [board]
---

The commands the board shows are now `winter hub` commands that name your hub, and your tenant where they act in one, so
they act on what you are looking at whatever your terminal's defaults are. A command with nothing left to fill in can be
copied. The hub's address comes from `public_url` in `blizzard-hub.toml`; while that is unset, the command shows `<hub>`
in its place. A chunk that cannot be loaded now shows the command that reads it. The commands a `forge-auth` escalation
ends with name your tenant and hub the same way.
