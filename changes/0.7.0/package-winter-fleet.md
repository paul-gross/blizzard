---
kind: changed
breaking: true
surfaces: [cli]
upgrade-guide: the-package-and-its-command-are-named-winter-fleet
---

The Python distribution is `winter-fleet`, no longer `blizzard`, and its import package is `winter_fleet`. The release's
wheel, requirements files and bill of materials carry the new name.

## Upgrade

Stop the services, then remove the old distribution before the new one goes into the same virtualenv: the upgrade guide
gives both commands.
