---
kind: changed
surfaces: [cli]
---

`winter hub` saves sign-ins in `$XDG_STATE_HOME/winter/fleet/sessions.json` (default `~/.local/state`) instead of the
config folder, so once the old files are deleted, a config folder kept in git holds no token. A saved sign-in keeps
working: the old file under `~/.config/winter/fleet/` or `~/.config/blizzard/` is read until the next sign-in, or
sign-out of a saved session, carries its sessions into the new file, after which the old file can be deleted. Going back
to an older release may need a new sign-in. On macOS the file stays where it is.
