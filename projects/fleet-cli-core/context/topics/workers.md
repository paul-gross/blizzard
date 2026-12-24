---
title: Workers
when_to_read: When a session works a leased node-step, or you need to tell a fleet worker from an interactive session
links:
  - delivery
  - runner-hosts
---

# Workers

A worker is an agent session a runner spawns to carry out one leased node-step of one chunk. Its runner, chunk, lease
and environment arrive in its execution context. A session that was not spawned that way is not a worker, whatever it is
reading or helping with.

## Assignment versus participation

| Session                                 | Where its scope comes from                               | What it may do                                                                      |
| --------------------------------------- | -------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| Leased fleet worker                     | The execution context the runner supplied with the lease | Its node's step through the `Worker:` commands, within that lease, until it ends.   |
| Human operator or interactive assistant | The workspace binding and the person's own sign-in       | Inspect and act through `winter hub` within that person's authority; never a lease. |

Never infer a lease, chunk or runner from a directory name, an environment you happen to stand in or a running process.
An interactive session that copies a worker's variables does not become one; the hub refuses a lease that is not live.

## The worker's commands

`winter runner --help` lists the leased-step interface under `Inside an agent's session`; a command whose own help
begins `Worker:` is part of it, and the rest are the host operator's. Each reads its identity from the execution
context, never from an argument you invent.

<!-- context-example: syntax-only -->

```sh
winter runner work-items <chunk-id>
```

<!-- context-example: syntax-only -->

```sh
winter runner chunk history
```

<!-- context-example: syntax-only -->

```sh
winter runner artifact list
```

<!-- context-example: syntax-only -->

```sh
winter runner artifact get <artifact-name> --node <node-name> --content
```

<!-- context-example: syntax-only -->

```sh
winter runner ask "<question>"
```

| Interface                                    | Use                                                                                                           |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `work-items`                                 | The chunk's work items as their tracker reports them; read them instead of guessing the task.                 |
| `chunk history`, `chunk asks`, `chunk notes` | How the chunk got here, the questions already asked, and notes people left; a person's answer binds the step. |
| `artifact list`, `artifact get`              | What earlier steps published and what your step consumes.                                                     |
| `artifact create`, `artifact commit`         | What your step produces: an asset on stdin, or a pushed commit by its full revision.                          |
| `ask`                                        | A question only a person can decide; the step waits for the answer.                                           |

Which artifacts and prompts a step consumes and produces is declared by its graph and delivered with the step. This
guide explains the commands; it never names a graph's artifacts or reproduces a step's prompt. `heartbeat` and
`session-end` fire from the worker's hooks; never run them by hand.

## Ending the step

A worker's step ends when its session ends. Finish within the lease, publish what the step declares, and ask rather than
guess when a choice belongs to a person. Landing the chunk is the hub's step, not the worker's: see `delivery`.
