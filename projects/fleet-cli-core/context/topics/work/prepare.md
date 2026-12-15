---
title: Prepare work
when_to_read: When bringing work into the hub, grouping it, declaring prerequisites, ordering it or promoting it
links:
  - work/inspect
  - connection
---

# Prepare work

The hub can ingest, group, order and promote work; that is capability, not approval. Which work may run, and in what
priority, is your tenant's policy, declared in your workspace binding. Ask when the policy is missing or silent.

## Check the destination

Read the project before minting work, and check no existing chunk already owns the work.

<!-- context-example: syntax-only -->

```sh
winter hub project get <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub chunk list --project <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

Confirm the work source and landing repositories are linked to that project. A clone or a workspace declaration links
nothing on the hub; missing configuration needs its own authorization.

## Bring work in

Ingest work items by pointer — `source:ref`, `source#ref` or a work-item URL. One batch mints one chunk, so batch only
work meant to run together. Or author a fresh hub item, which mints its own chunk. Both leave the chunk not ready.

<!-- context-example: syntax-only -->

```sh
winter hub chunk ingest <pointer> --project <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub item create --title <title> --body-file <path> --project <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

## Shape before promoting

Group, then declare prerequisites, then promote: grouping and new dependencies are refused once a chunk is claimed or
finished, and a promoted chunk can be claimed at once.

| Command                                              | Choose it when                                                                                                |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `chunk group <chunk-id> <merge-id>...`               | Unclaimed chunks in one project should become one unit; the first keeps its status and gains their items.     |
| `chunk depend <chunk-id> <prerequisite>`             | `<chunk-id>` truly cannot start until `<prerequisite>` is done; it waits on it. Refused if it closes a cycle. |
| `chunk release-dependency <chunk-id> <prerequisite>` | A declared prerequisite turns out not to be one.                                                              |
| `chunk promote <chunk-id>`                           | The work is approved and prepared; it joins the ready queue at the tail, or right after `--after`.            |
| `chunk demote <chunk-id>`                            | A ready chunk not yet claimed, delivering or waiting on a human should return to the backlog.                 |

<!-- context-example: syntax-only -->

```sh
winter hub chunk group <chunk-id> <merge-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub chunk depend <chunk-id> <prerequisite-chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub chunk promote <chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

Declare only true prerequisites: a dependency for ordering preference starves work that could run. A prerequisite
satisfies its dependent only when **done** — stopping it does not, and marking it done just to unblock misstates its
outcome. Do not dodge a refusal by minting duplicate work.

## Order the queues

The backlog holds not-ready chunks; the ready queue holds promoted ones. Order is priority, not a dependency guarantee,
and both lists span every project in the tenant — read the whole list and your priority policy before moving anything.

<!-- context-example: syntax-only -->

```sh
winter hub queue get --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub queue move <chunk-id> --after <other-chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub backlog move <chunk-id> --front --tenant <tenant-id> --hub-url https://factory.example.invalid
```

A ready chunk still needs an eligible runner with capacity and no remaining hold. If a promoted chunk does not start,
inspect it rather than promoting or reordering again.
