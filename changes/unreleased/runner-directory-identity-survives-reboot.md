---
kind: fixed
surfaces: [wire, board]
---

A runner that restarted with jobs in flight could stop advancing every job after a reboot. On filesystems such as btrfs
the device number of a directory can change at each mount, and the runner compared it against the one it recorded for
each job's scratch directory: a resumed job failed with `Scratch directory ownership mismatch` on every tick,
directories left from before the reboot were not deleted, and named shell checks in an environment acquired before the
reboot failed with `check binding replaced`. The runner now records only a directory's inode and checks live that the
directory sits on the same device as the directory holding it. Records and check manifests from earlier releases keep
working, so no manual step is needed. A scratch directory that really is not the job's now escalates that job alone,
with the new cause `scratch-directory-refused` and an event naming the directory, without spending a retry; the
directory is kept, and the runner's other jobs carry on, also across a restart.
