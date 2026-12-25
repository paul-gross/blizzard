---
title: Exit codes
when_to_read: When a script needs to tell from a client's exit code what happened
---

# Exit codes

| Code      | Meaning                                                                                           |
| --------- | ------------------------------------------------------------------------------------------------- |
| 0         | The command did what it was asked                                                                 |
| 1         | The command failed: the hub or runner refused it, it could not be reached, or a local step failed |
| 2         | The command line was wrong: an unknown command, option or guide, or a missing or invalid value    |
| any other | Only from a runner's takeover: the exit code of the session you continued, or 128 plus its signal |

A refusal prints its reason on standard error, then a tip line when there is something to do next. With `--json`, a
failure still exits 1 or 2; `winter runner status --json` prints its error as JSON on standard output.

The worker hooks `heartbeat` and `session-end` fail soft: a missing lease or an unreachable runner prints a line on
standard error and exits 0. Only two spellings of an identity variable that disagree make them exit 1.
