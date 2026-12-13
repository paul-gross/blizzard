---
kind: added
surfaces: [config, http-api, wire]
---

Each `[[subscription]]` has two new live settings. `unconfirmed_grace_seconds` (default 3600) is how long past a
usage-limit hold's expected reset the floor waits for a confirming usage sample before it opens. `assumed_reset_seconds`
(default 1800) is the reset assumed for a usage limit that names none. Both are set in the host file, through the
subscription record's API and CLI, or on the runner's Settings tab.
