# Flows

A **flow** is one repository branch that work lands on — the chunk's effective branch for the repository
([repositories.md](./repositories.md#how-delivery-uses-a-record)). Every hub step that lands work — `deliver` on the
default graph — is a **submission** to the flow of each branch it holds, and the hub takes it as a **turn** on those
flows, one at a time per flow. A flow's **line** is its open submissions in the order they arrived. Landings on
different branches run side by side; chunks landing on one branch take turns in arrival order, whichever projects they
belong to. The board, the CLI, and the API below read the same line the hub drives.

## Places in the line

Each open submission holds a place on every flow it submitted to. Its state is the same on all of them:

| State            | Meaning                                                                                                                |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `landing`        | Its turn is open now.                                                                                                  |
| `next`           | It may take a turn, and nothing that arrived before it on any of its flows may.                                        |
| `waiting`        | It may take a turn, behind one that arrived before it.                                                                 |
| `polling`        | Its last turn found its checks still running; it takes no turn until its next poll is due, and says when that is.      |
| `awaiting-merge` | Its last turn found the change waiting on a merge; it takes no turn until its next poll is due, and says when that is. |
| `passed-over`    | Its chunk is not `delivering` — paused or needing a person — so the line moves on without it until it is again.        |

Its **position** on a flow is 1 while it is `landing` or `next`. Otherwise it is 1 plus the submissions ahead of it on
that flow that may take a turn now, so a paused chunk or one waiting on a poll does not hold the others' numbers back.

Every place also carries `in_line`, the hub's judgement of whether it holds a position in the line: true for `next`,
`waiting`, and `polling`; false for `landing`, `awaiting-merge`, and `passed-over`. A reader takes it from there rather
than sorting the states itself, and treats a state it does not know as not in line.

A submission that has landed on some of its flows keeps holding them until its verdict, so a flow's line still shows it
there, ahead of the submissions behind it. A chunk's own places — on its card, its list row, its detail and in
`winter hub chunk get` — leave out the flows it already landed on or whose repository was resolved as needing no code,
naming only what is left to land.

## The record

A flow's **record** is every entry written about it, newest first: each submission, each turn's start and end, each
landing with the revision it left the branch at, and each withdrawal with why the submission left. A flow's **last
verdict** is its newest turn whose outcome closed its submission — `landed`, or a failure that sent the chunk back to
build. A turn that is still polling, was interrupted, or was cut off at its deadline is not a verdict. Each `turn-ended`
entry carries a `verdict` only when its answer closed its submission: `landed` when the submission landed, `bounced` for
any other closing answer. It is empty for a turn that judged nothing — a wait (`pending`, `awaiting-merge`), an
interruption, a cut-off, an escalation, or a superseded turn — and for a fenced turn, whose answer closed nothing,
including one whose submission was later closed another way, such as by a withdrawal. Its `wait` flag is set only when
the turn waited, on `pending` or `awaiting-merge`, and its `rework` flag only when its answer closed the submission and
sent it back as routine rework a later step takes up rather than as a failure — today a `conflict`, a branch that no
longer merges cleanly onto its base. A fenced conflict turn routed nothing back and is not rework. A bounce is rework on
the same terms: a `conflict` bounce whose turn routed the chunk back. One past the node's bounce cap escalates to a
person instead and is not rework. The Delivery tab reads rework as amber waiting, not a failure. A flow's **last
landing** is its newest `landed` entry.

## Reading flows

`GET /api/chunks/{chunk_id}/landing-facts` reads the chunk's durable repository landing facts. It requires fleet-view
permission and only reads the selected tenant. `items` are ordered by ascending `sequence` (write order, not repository
name or timestamp), each carrying `repo`, `commit_hash`, and `landed_at`. Pass `limit` and the returned `next_cursor` as
`cursor` to continue; a null cursor ends the history. This history does not synthesize facts for legacy marker-only
landings. The existing chunk detail's `landed_repos` remains alphabetically ordered by repository.

`winter hub flow list` prints each active flow: its branch, the turn open on it, its line with each chunk's state and
position, and its last verdict and landing. A flow is active while a chunk is in its line or it changed in the last 48
hours; `--all` prints every flow. `winter hub flow get <flow>` prints one flow the same way. With `--record` it prints
the flow's record instead, newest first, up to `--limit` entries (50 by default). Both take `--json` for the raw
response body. `winter hub chunk get <chunk>` prints a line under the chunk's status for each place it still has to land
on.

The same reads over HTTP:

| Route                                     | Answers                                                                                                                              |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `GET /api/flows`                          | The tenant's flows in resource order, each with its open turn, its line, and its last verdict and landing.                           |
| `GET /api/flows?active=true`              | Only the active ones.                                                                                                                |
| `GET /api/flows/{flow_id}`                | One flow, or 404 for one the tenant does not hold.                                                                                   |
| `GET /api/flows/{flow_id}/record`         | The record newest first, up to `limit` entries (50 by default, 200 at most); pass the page's `next_before` as `before` for the next. |
| `GET /api/chunks`, `GET /api/chunks/{id}` | Each chunk's `flow_places`; the named chunk also carries its `flow_record`, every entry its submissions wrote, oldest first.         |

Flows are the tenant's, not a project's: a branch's line is shared by every project landing on it, so the flow routes
take no `?project=`. Each entry written to a record is announced on the hub's event stream as a `flow-changed` frame,
which is how the board's place lines and its Delivery tab move live.

The chunk detail's `artifacts` also includes delivery markers such as `delivery-pr/<owner>/<repo>/<number>`. Each
artifact's nullable `produced_at` is its stored production timestamp; for a parked change this marker timestamp starts
the repository's review-expiry clock. `recorded_at` is instead decoded from the artifact ID and is not the clock park
expiry evaluates. Read these fields from `GET /api/chunks/{id}` using a credential authorized to read that tenant's
chunk.

`GET /api/chunks/{chunk_id}/flow-submissions` lists a chunk's submissions in arrival order, including the IDs of the
flows held and the repository terms captured on the first turn. Terms are empty before capture and retain their policy,
park timeout, and landing position even if configuration changes. Flow IDs are in resource order; terms are in
repository ID order. A submission may hold no flows.

`GET /api/chunks/{chunk_id}/flow-submissions/{submission_id}/turns` reads that submission's turns, including turns with
no flows. Results are ordered by descending turn ID (a stable order, not a guarantee of start-time order). Each has a
start time and nullable end time and outcome. The default page size is 50, with a maximum of 200; pass `next_before` as
`before` to continue. A null `next_before` ends the history. Both reads require fleet-view permission, reject runner
principals, and are restricted to the selected tenant; unknown or foreign chunks and submissions return 404.
