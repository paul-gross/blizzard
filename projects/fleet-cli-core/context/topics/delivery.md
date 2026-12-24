---
title: Delivery
when_to_read: When a chunk is landing, waiting to land, or its landing failed
links:
  - workers
  - runner-hosts
---

# Delivery

Delivery is the graph step where a chunk's work lands on its repositories' base branches. The hub runs it; no worker
session is involved. Read its state from the fleet, not from this guide.

<!-- context-example: syntax-only -->

```sh
winter hub chunk get <chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub flow list --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub events --chunk <chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

`chunk get` shows whether the chunk is delivering and which node it stands on, and — once a repository has landed —
`landed <n> of <total>` with the repositories that landed: a chunk delivering to several repositories lands on each on
its own, and a repository resolved as needing no code leaves the total. `chunk list` marks a partly landed chunk
`[landed <n> of <total>]`, or `[landed <n> of <total>, ended]` once the chunk is done or stopped. `flow list` shows each
target branch's line of chunks waiting to land and what landed last. `events` shows what happened to the chunk on its
way: each landing, each refused credential, each escalation and its cause. A landing visit that bounces writes findings
for the worker that repairs it, one section per repository opening with its cause.

## Policy, checks and mergeability

Each repository carries its own landing policy, and its findings name a cause from a fixed list. Diagnose in this order,
because each answer changes what helps:

| Question      | Where to look                                                    | What it decides                                      |
| ------------- | ---------------------------------------------------------------- | ---------------------------------------------------- |
| Which policy? | `winter hub repo get <repository>`                               | `merge-on-checks`, `fast-forward` or `park`.         |
| Which checks? | `winter hub repo check list <owner>` and the forge's check runs  | A red, pending or missing check holds the landing.   |
| Mergeable?    | The chunk's events and the cause each repository's findings name | A conflict or forbidden history bounces to a worker. |

`merge-on-checks` merges once checks and history permit, `fast-forward` advances the base to a checked revision, and
`park` opens a change for a person to merge. A successful read with no checks at all is not green: an empty result
waits, then escalates as missing checks unless the repository opted out of CI.

A wait is not a failure. A pending check or a parked change yields its branch and is polled again; a bounce routes the
chunk to the node its graph names; an escalation waits for a person. None of them is fixed by retrying the landing by
hand.

## An external merge is not graph completion

Under `park`, a person merges the change on the forge. The hub recognizes that merge at its actual revision on its next
poll and records the landing. Merging a change on the forge yourself, under any policy, lands that repository's code and
nothing else: the chunk still stands at its delivery node until the hub records it, and other repositories in the same
chunk may still be waiting.

Landing is not the end of the graph either. The graph may route the chunk to further steps after it lands; only its
terminal node makes it `done`. Do not mark a chunk done because its code is on the base branch, and do not merge a
change the policy is still deciding.

## Changing delivery

Repository policy, checks, credentials and graph routing are operator configuration. Inspecting them needs read access;
changing them needs the operator's authority and is a separate task from diagnosing one chunk. When the cause is a
policy, check or credential you cannot change, report the chunk, repository, cause and evidence to whoever can.
