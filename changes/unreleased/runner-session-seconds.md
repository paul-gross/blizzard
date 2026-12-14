---
kind: added
surfaces: [config]
---

The host's `auth.session_seconds` sets how long a sign-in to the runner's pages lasts, in seconds; unset, it stays 8
hours (`28800`). It is a live host setting: a change reaches the next sign-in without a restart.
