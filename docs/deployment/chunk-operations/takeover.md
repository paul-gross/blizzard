# Taking over a parked session

`winter runner takeover <chunk_id> [--force]` continues a parked chunk's worker session interactively in your own
terminal.

## Running the verb

Run it as the service account, like every socket verb — [runner-doors.md](../runner-doors.md) owns that, the
`--dir`/`--runner-url` transports, and `--runner`, which names the host's runner holding the chunk. On a split
deployment, run it on the runner's own host: the wrong host refuses with the not-held message even while the session is
alive elsewhere.

Every refusal is a 409. `ChunkNotTakeable` when this runner does not hold the chunk, when no resumable session sits
behind its most recent lease, or when a takeover is already open; `LiveWorkerConflict` when the chunk has a live worker
attempt — pass `--force` to supersede the attempt instead of refusing; `SubmissionPending` when, even under `--force`,
the attempt has already submitted — let it land, then `requeue`; and `UnknownHarnessError` or `UnavailableHarnessError`
when the recorded session's owner is unresolvable on this runner. The check is against the runner's actual held session
state, never the escalation's composed commands — a takeover can succeed against an escalation carrying neither.

## What the daemon does

It records a takeover fact with the daemon first — so no loop step can respawn or judge the held session — then execs
the harness's resume command as your terminal's child, marking the takeover ended on exit, even on Ctrl-C. Opening a
takeover mints a fresh lease capability token, invalidating the previous one; but it is the open takeover fact, not a
fresh lease, that authorizes the verbs: a worker verb's lease resolves as either that lease's own activeness or an open
takeover naming it, so the referenced lease — usually already closed, ordinary for a parked or escalated chunk — serves
unchanged in id, node, and epoch.

The daemon supplies a bounded environment — the lease's `BLIZZARD_*` identity vars plus its own `PATH` and `HOME` —
layered over your terminal's; nothing more leaves the daemon, and the terminal environment underneath carries an
operator caveat owned by [worker-spawn.md](../worker-spawn.md). That `PATH` already carries the operator's
`[runner.worker] path_prepend`, the same worker-spawn setting owns, so a takeover resolves the same version-manager
tools the taken-over session did. Under it, the session's `winter runner` verbs (`ask`, `artifact`) reach the runner
when that `PATH` carries `winter`, and the bare `winter-fleet` binary resolves to the deployment's venv. The exec on
Claude Code reasserts the `--permission-mode` that `[runner.harness] autonomy` maps to (or the legacy
`harness_permission_mode` override), but never `--permission-prompts none`: you are present to answer prompts. On
OpenCode the exec carries no `--auto` under any value and none of the `deny` overrides `normal` composes for unattended
launches: you are present to answer asks. The mapping is owned by
[worker-spawn.md](../worker-spawn.md#harness-autonomy).

You act on the hub with your own sign-in: the daemon forwards neither the `WR_FLEET` mark nor a hub token. On OpenCode
2, whose sessions keep the environment their last turn gave them, taking over a session that carries the mark replaces
its environment and its subagents' with your terminal's, less those two names; when the service refuses that, the
session is not opened.

A taken-over session loads neither the runner's settings nor the operator's harness-config bundle, and installs no
heartbeat or session-end hooks: quitting records no done-signal against the lease, and liveness stays a
daemon-spawned-worker concern. The takeover ends when you exit — the CLI PATCHes it closed — and the hub closes it when
the chunk reaches a terminal status; the end-PATCH is idempotent, so a session stopped from the board mid-takeover exits
cleanly.

## Handing the chunk back

Once you have worked a needs_human chunk, end the session and hand the chunk back to its runner with
`winter runner requeue <chunk_id>`: one more try at its current node, with its retry budget carried over. Add
`--note <text>` to tell the next session what you changed or decided. The note reaches every later session on the chunk
as a `requeue` note, recorded under the runner's name ([control-verbs.md](../control-verbs.md#notes-to-later-sessions)).

## A stranded takeover

A client that dies mid-session (a dropped SSH connection) can leave its takeover open, and `winter runner requeue` is
refused while one is. End it with `winter runner takeover <chunk> --end`: it finds the chunk's open takeover, closes it,
and starts no session. After that the loop may touch the chunk's session again, and requeue is no longer refused for a
takeover. With nothing open it says so and exits 0, so it is safe to repeat. `--end` and `--force` are mutually
exclusive. `winter runner status` lists every open takeover.

A runner crash during `winter runner takeover --force` can cut the entry short, after the runner recorded it but before
it handed you the session. On restart the runner finishes what the entry began, killing the displaced worker, and ends
that takeover. Enter again; the retry is admitted as a fresh entry. A takeover you were already in is left open.

## The verb versus the raw resume string

For a runner-composed escalation the takeover verb, not the escalation record's raw resume string, is the supported way
in; `winter runner status` prints the wrapped verb as a `takeover:` line above the raw `resume:` string, and the runner
panel's chunk dock shows it as the primary command with a Copy button. The raw string resumes the transcript with
neither the permission mode nor the identity env: it runs at the harness's interactive permission default, and its
`winter runner` verbs cannot reach the runner — read and edit only. The board renders the wrapped verb as the primary
copyable command; the raw string is demoted to a collapsed unwrapped-fallback disclosure, present only when the
escalation carries one.

Above the commands, the board's escalation panel states why the chunk escalated — a sentence chosen by the escalation's
cause, followed by its short detail. A hub-authored cause (`bounce-cap`, `migration-target-unresolvable`,
`hub-action-missing`, `hub-action-stuck`, `unroutable-outcome`, `escalate-choice`) never names a worker. An
`escalate-choice` escalation, written for a worker's taken choice and a gate's resolved choice alike, says only that a
choice escalated the chunk, with any assets the node's step produced on the chunk beside it. An escalation with no
recorded cause reads as a neutral "Escalated" naming no actor. `winter runner
status` prints, beneath a
`no-acceptable-harness` escalation, each harness's id, availability, and health cause.

Which commands an escalation carries, and whether its session is reachable through takeover at all, is owned by
blizzard-context's
[`domain/humans/escalation.md`](https://github.com/c5xlabs/winter-fleet-context/blob/master/domain/humans/escalation.md).

## When no runner can enter

Only when no runner can enter the session does resolving an escalation mean acting on the chunk directly — reading its
bounce history or migration guidance — and requeuing. For work finished outside the fleet, stop the chunk instead,
closing the escalation with it — [control-verbs.md](../control-verbs.md) owns the verb.

An `owner-unresolvable` escalation refuses a takeover the same 409 way while its recorded harness stays unresolvable —
[observability.md](../observability.md) owns why and the remedy.
