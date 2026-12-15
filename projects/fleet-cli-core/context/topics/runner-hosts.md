---
title: Runner hosts
when_to_read: When checking whether runners are available, or administering the machine that runs them
links:
  - workers
  - delivery
---

# Runner hosts

A runner host is a daemon on one machine. It owns that machine's workspaces and subscriptions and runs one or more
runners, each of which claims chunks and spawns workers. Two kinds of task touch it, from different places.

## Remote availability versus host-local control

| Task                                     | Where it runs                        | Commands                                                                                                              |
| ---------------------------------------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| See whether runners are online or paused | Any machine with a hub client        | `winter hub runner list`, `winter hub runner get <runner-id>`                                                         |
| See which hosts report in                | Any machine with a hub client        | `winter hub runner-host list`                                                                                         |
| See a host's capacities and held work    | The machine responsible for the host | `winter runner status`                                                                                                |
| Pause, start, requeue or take over       | The machine responsible for the host | `winter runner pause`, `winter runner start`, `winter runner requeue <chunk-id>`, `winter runner takeover <chunk-id>` |

<!-- context-example: syntax-only -->

```sh
winter hub runner-host list --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub runner get <runner-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter runner status --dir <host-dir>
```

Reading availability through the hub changes nothing and needs no access to the host. Host-local commands reach the
daemon through `--dir` or `--runner-url`, which only the machine responsible for it has. Having a runner client
installed does not make your machine that one; if your workspace binding says it administers no host, stop at the hub's
view.

## Who owns a host

Host administration belongs to its host operator: the person responsible for that machine. Adding, enrolling and
retiring runners or hosts, editing workspaces and subscriptions, and rotating tokens are their tasks, even where your
sign-in could issue them. If a host looks offline or stuck and you are not its operator, report what the hub shows —
which host or runner, since when, and the chunks it holds — and hand off.

## Restarts reach every worker

Restarting a host's daemon or its service interrupts every runner it hosts and every worker session they spawned, not
just the one you care about. Each chunk they hold must then be resumed or recovered, and work a worker had not yet
pushed may not survive. Pausing one runner is narrower: it starts no new worker process, so each chunk it holds halts at
its next step boundary while other runners carry on.

<!-- context-example: syntax-only -->

```sh
winter runner pause --runner <runner-name> --dir <host-dir>
```

Never restart a host, or kill a runner process by name or pattern, to fix one chunk. Use the chunk's own controls on the
hub, and leave the host to its operator.
