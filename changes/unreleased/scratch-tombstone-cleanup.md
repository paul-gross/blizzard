---
kind: fixed
surfaces: [cli]
---

A worker scratch directory that cleanup cannot delete no longer stops `winter-fleet runner host` from starting. When a
directory inside a closed run's moved-aside scratch is unreadable, such as the mode-`000` `work/work` an overlayfs
leaves behind, cleanup gives the owner access to the directories inside it, without following symlinks, and retries. One
that still cannot be deleted is logged as a warning naming its path, and the host starts; the next start retries. A
failed removal when a run closes is now logged instead of being dropped silently. A changed scratch root still waits
until the previous root's leftovers are deleted.
