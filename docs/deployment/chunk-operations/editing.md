# Editing an unclaimed chunk

A chunk's pinned graph and its default model, effort, and harness set are editable through `PATCH /api/chunks/{id}` only
while the chunk is unclaimed — `not_ready`, or `ready` with no runner holding it; any other status refuses 409. The
PATCH can carry any of `graph_id`, `default_model`, `default_effort`, `default_harnesses`, `environments_wanted`,
`intended_migration`, and `urgency`, all-or-nothing — the urgency with its own, wider window ([Urgency](#urgency)): a
supplied field outside its own editable window refuses the whole request — a 409 naming the field, except the
already-moved refusal, which names the chunk and points at migration — and nothing is applied. The CLI client is
`blizzard hub chunk set`, which requires at least one option.

## Re-pinning the graph

`blizzard hub chunk set --graph <graph-id>` re-pins the graph; the board's graph view is read-only, so re-pinning is the
CLI's alone. `--graph`, like `PATCH graph_id`, resolves a graph id only — never a name, unlike migration's `--to-graph`.
Naming the chunk's current pin is a no-op, even when that graph has since retired, so any defaults sent with it still
apply. The edit also requires that the chunk has never moved, and unclaimed and never-moved are not the same thing: a
chunk that was claimed, ran a node, and was detached derives `ready` again while standing on a node of its pinned graph,
and re-pinning it would strand that node, absent from the new graph — so it is refused 409. A retired target graph is
the graph edit's other extra 409, named by the retired graph id; the already-moved check runs first, so a
moved-but-unclaimed chunk aimed at a retired graph reports the move, not the retirement.

When the window has closed, reach for the operations built for it: moving a chunk that has run is `chunk migrate`
([migration.md](./migration.md)), and moving one eagerly right now is `chunk restart`
([control-verbs.md](../control-verbs.md)).

## Default model, effort, and harnesses

`blizzard hub chunk set` takes `--default-model` and `--default-harnesses` repeatably — both order-significant — plus
`--default-effort`. `default_model` and `default_harnesses` are prioritized preference lists resolved at session mint,
harness-primary/model-inner ([worker-spawn.md](../worker-spawn.md) owns that resolution order); `default_effort` is a
single value. The entry vocabulary — `blizzard:` tier aliases or harness-native names for model, harness ids for
harnesses — the runner-side alias tables, and the rule that the hub interprets none of the three are owned by
[worker-spawn.md](../worker-spawn.md); hub-side, all three defaults are opaque strings.

A blank `default_model` entry is 422; `default_harnesses` rejects a blank entry the same way, plus a duplicate one — a
uniqueness rule `default_model` doesn't carry. An empty list and an explicit null effort are real express-no-preference
values, not leave-unchanged, and an empty `default_harnesses` list is the same real clear. None of the three is
reachable from the CLI — `chunk set` omits an empty `--default-model`/`--default-harnesses` and an unset
`--default-effort` from the request body entirely — so expressing no preference takes the raw PATCH.

The defaults name no node to strand, so only the unclaimed window binds them. A session surface inherits them field by
field: independently for model, effort, and harnesses, the precedence is the graph's `sessions:` declaration, then the
chunk default, then the runner default — so a `sessions:` entry declaring only `model` still inherits the chunk's
`default_effort` and `default_harnesses`. Deliberately, no web surface edits the defaults; read-back is `chunk get` or
the detail payload's `default_model`/`default_effort`/`default_harnesses` fields.

## Environment demand

Set the number of environments a chunk wants with a positive integer, while it is unclaimed:

```sh
blizzard hub chunk set <chunk-id> --environments-wanted 3
blizzard hub chunk get <chunk-id>
```

The equivalent PATCH field is `environments_wanted`; it accepts integers from 1 through 2,147,483,647. Values outside
that range and `null` are refused with 422. Omission leaves it unchanged, and a new chunk defaults to one. The set
response and chunk detail report the demand, as do the chunk list and queue entries. Demand is distinct from the list's
`environment_count`, which counts environments a live route currently holds and is zero when the chunk is unrouted.

## Urgency

`blizzard hub chunk set --urgency <urgency>`, or `urgency` on the PATCH, sets the chunk's [urgency](../urgencies.md), by
id or slug. Its window is wider than the build properties': any chunk not yet `done` or `stopped` takes it, claimed or
not, and a finished one refuses 409. An urgency naming none is refused `422 urgency_unknown`, a retired one
`422 urgency_retired`, and an explicit `null` `422`, since a chunk always carries an urgency.

The edit leaves the chunk's rank alone: it keeps its place in its list. Naming the urgency the chunk already carries
writes nothing. An edit that changes the urgency publishes the queue's change beside the chunk's, so a board reading the
queue sees it. The CLI prints the urgency it changed to.
