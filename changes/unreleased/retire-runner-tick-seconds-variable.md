---
kind: removed
surfaces: [config]
retires: deprecate-runner-tick-seconds-variable
breaking: true
breaks:
  - BZ_RUNNER_TICK_SECONDS
---

A runner host no longer reads `BZ_RUNNER_TICK_SECONDS`. A timed host's interval comes from the `tick_seconds` its
settings store holds, else the one its host file states, else the 30-second default; a set variable seeds nothing and
earns no warning.

## Upgrade

Before upgrading, move the value of `BZ_RUNNER_TICK_SECONDS` into the host file as `tick_seconds = <seconds>`, or run
`blizzard runner settings set tick_seconds <seconds> --host`, then unset the variable. A host that skips this ticks at
the interval its store or file holds, or at the default when neither holds one.
