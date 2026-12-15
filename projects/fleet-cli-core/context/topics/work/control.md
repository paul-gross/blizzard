---
title: Control work
when_to_read: When you are authorized to pause, resume, retry, release, move or end a chunk
links:
  - work/inspect
  - work/respond
---

# Control work

These are mutations, not probes. Inspect the chunk, confirm its project and your authority for the change, and reread it
just before acting. Each acts on exactly one chunk.

## Choose by consequence

| Command                    | Scope and consequence                                                                                                                                 |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `chunk pause <chunk-id>`   | Parks a claimed chunk's worker, keeping its claim and capacity, or holds an unclaimed one out of the queue. Reversible.                               |
| `chunk resume <chunk-id>`  | Lifts a pause; the chunk continues from its current node. Clears no other hold.                                                                       |
| `chunk requeue <chunk-id>` | Closes an open escalation and retries at the current node; at a human gate it waits on a decision instead. Use after fixing why it escalated.         |
| `chunk restart <chunk-id>` | Stops the running worker and re-enters at a node on a fresh session now, closing any open decision undecided. `--node` or `--to-graph` can skip work. |
| `chunk detach <chunk-id>`  | Releases the runner's claim; the chunk stays at its node. Clears no escalation or other hold.                                                         |
| `chunk stop <chunk-id>`    | Abandons the chunk for good and releases its claim. Irreversible; it never runs again and undoes nothing already landed.                              |
| `chunk done <chunk-id>`    | Hand-completes the chunk from any status, skipping its remaining steps and releasing its work items. Not proof of delivery.                           |

Prefer the smallest control that fixes the problem. A note on requeue or restart binds every later session, so state the
actual resolution:

<!-- context-example: syntax-only -->

```sh
winter hub chunk requeue <chunk-id> --note <note> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub chunk pause <chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

Answering a question does not lift a pause; releasing a claim does not settle a decision.

## Verify the effect

Read the chunk and its events again after an accepted change. Hub acceptance and runner reconciliation are separate, so
the effect may land on the runner's next tick. On a refusal, reread the state and understand the reason rather than
trying neighboring commands until one succeeds.
