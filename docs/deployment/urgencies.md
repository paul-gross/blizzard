# Urgencies

Every chunk carries an urgency: how soon the tenant wants it worked. A tenant's urgencies are one ordered set, most
urgent first, and one live urgency of it is the tenant's **default**, the one every new chunk takes when nothing names
another. The set, its order, and the default belong to the tenant, not to a project.

## The set, the order, and the default

A new tenant starts with one urgency, `standard`, slate and with no mark, and its settings name `standard` as the
default ([tenants.md](./tenants.md#creating-renaming-and-deleting-a-tenant)). `winter-fleet hub migrate` gives every
tenant that existed before urgencies the same `standard` and default, and gives every chunk it already held that
urgency.

The order runs from the most urgent to the least. A created urgency lands at the least urgent end unless it is placed
first or just after another. Two reorders move it later:

- **Set the whole order.** The list names every live urgency exactly once. A list that leaves a live urgency out, names
  a retired one, or names one twice is refused `422 urgency_order_incomplete`, and one naming an urgency the tenant does
  not hold `422 urgency_unknown`. Setting the order that already stands writes nothing.
- **Move one urgency** just after another, or first. A retired urgency, an urgency the tenant does not hold, and a move
  after itself are refused `422`. A move to where it already stands writes nothing.

The default is a field of the tenant's settings, a record every tenant holds from its creation and which is only shown
and edited. Changing the default moves no chunk; it decides only what is minted from then on. A default naming no
urgency of the tenant is refused `422 urgency_unknown`, a retired one `422 urgency_retired`, and an explicit `null`
`422`.

## The chain

A new chunk takes the urgency of the first link of its chain that names one:

1. The urgency the mint states: `--urgency` on `chunk ingest`, `item create`, `routine run`, and
   `garden-proposal accept`, or `urgency` on their requests, by id or slug.
2. For a chunk a cadence mints, its chore's override ([cadences.md](./cadences.md#the-record)).
3. For a routine's run, its routine's default urgency ([routines-and-scopes.md](./routines-and-scopes.md#routines)).
4. The tenant's default.

A stated urgency naming none is refused `422 urgency_unknown`, and a retired one `422 urgency_retired`. A chore's or a
routine's urgency that is retired names none, so the chain falls through to the next link. The chain is resolved under
the mint's locks, so an urgency retired while the mint is in flight never lands on its chunk. A `garden-proposal accept`
that mints no work item is refused `422` for stating an urgency.

A chunk's urgency is changed afterwards through `chunk set --urgency`
([chunk-operations/editing.md](./chunk-operations/editing.md#urgency)). Grouping keeps the surviving chunk's urgency.
Every chunk view carries `urgency`, the chunk's urgency as `{urgency_id, slug}`; `chunk list`, `queue get`, and the
header line of `chunk get` show its slug.

## On the board

**Setup → Urgencies** at `/setup/urgencies` lists the tenant's urgencies in order, each with its color, name and slug,
the default marked `[default]` and a retired record `[retired]`; a filter includes retired records. With `config:edit`,
create and edit a name, color and emoji or image mark, and drag live rows to reorder them. The slug is fixed after
creation. The detail offers **Make default** on a live urgency that is not the default, and retire or enable; retiring
an urgency with open work asks where to move it and also requires `chunk:control`, and the default must first be
changed. Detail also shows its change history on a Revisions tab. On a phone the administration screen is read-only and
shows CLI commands for these actions.

The [board](./board.md#urgency-on-the-board) highlights unfinished, nondefault work and names the urgency read-only in
chunk details. Change a chunk's urgency through `chunk set --urgency`; Board cards, details and action menus do not edit
it. Accepted garden proposals offer a choice starting at the tenant default. A routine run can choose an urgency or
follow the routine default; a routine can follow the tenant default, and a cadence chore can follow the routine default.
These choices use the [chain](#the-chain).

The board polls its urgency configuration every 15 seconds while active, and refreshes on focus and reconnect, so a
change made elsewhere normally appears within that interval. Its lists remain in rank order, not claim order; what a
runner reaches for next is read through the CLI and API, as [a runner's next claim](#a-runners-next-claim) describes.

## The fields

| Field   | Meaning                                                                                                                                                                                                                              |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `slug`  | The handle, 1 to 64 lowercase letters, digits, and single inner hyphens. Fixed at create: an edit stating one is refused. A slug any urgency holds, retired or not, is refused `urgency_slug_taken`.                                 |
| `name`  | The display name, 1 to 128 characters with no leading or trailing whitespace; the slug when a create leaves it out.                                                                                                                  |
| `color` | A palette color (`red`, `orange`, `amber`, `lime`, `green`, `teal`, `cyan`, `blue`, `indigo`, `violet`, `pink`, `slate`) or a `#rrggbb` hex color; a create that leaves it out takes the palette color the live urgencies use least. |
| `emoji` | An optional mark: at most 16 code points, with no whitespace, control character, or ASCII letter, and a digit, `#` or `*` only as a keycap's base.                                                                                   |
| `icon`  | An optional mark: a PNG or WebP image of at most 32 KiB, its bytes matching its stated media type. SVG is refused.                                                                                                                   |

An urgency carries at most one mark, under the rules every [mark](./marks.md) follows: a write leaving both an emoji and
an icon set is refused `422 urgency_mark_conflict`. An invalid field is refused `422`, naming the field.
`GET /api/urgencies/{key}/icon` serves the icon with its media type, the digest of its bytes as the `ETag`,
`Content-Security-Policy: default-src 'none'` and `X-Content-Type-Options:
nosniff`, so a browser draws it and never
runs it; it answers `304` when `If-None-Match` names the digest, and `404` for an urgency carrying no icon.

A view of an urgency, from `GET /api/urgencies` or `GET /api/urgencies/{key}`, adds its `place` in the live order (`1`
the most urgent, `null` once retired), whether it is the `default`, its `revision`, `open_chunks`, how many chunks not
yet done or stopped carry it, and `retire_refusal`, why a retire by the reader would be refused
([Retiring](#retiring-with-work-moved-and-enabling)). `{key}` is an urgency's id or its slug.

```yaml
urgencies:
  - slug: urgent
    name: Urgent
    color: red
    emoji: "🔥"
  - slug: standard
    name: standard
    color: slate
urgency_order: [urgent, standard]
settings:
  default_urgency: standard
```

A [configuration document](./config-documents.md) declares the set in these three sections.

## Retiring with work moved, and enabling

Retiring an urgency takes it out of the live order. Its open chunks move to the urgency `move_to` names, in the same
write; finished chunks keep the urgency they carried. In the same write, every routine's default urgency and every
chore's override naming it is cleared, each with its own change row, so their runs fall through to the next link of the
chain. A retire is refused, in this order:

1. `409` of problem type `urn:blizzard:problem:urgency-is-default` for the tenant's default. Change the default first.
2. `409` of problem type `urn:blizzard:problem:urgency-in-use` when open chunks carry it and no `move_to` is named; the
   refusal counts them in its `open_chunks` member.
3. `422 urgency_unknown`, `urgency_retired`, or `urgency_move_to_self` for a `move_to` naming no urgency, a retired one,
   or the urgency being retired.

A retire that moves open chunks needs `chunk:control` beside `config:edit`, and is refused `403` without it. Retiring a
retired urgency writes nothing. The retire's change row lists `move_to` and `moved_chunks` beside the flip of `retired`
([config-changes.md](./config-changes.md)).

A view's `retire_refusal` says why a retire naming no `move_to`, by the caller reading the view, is refused, and is
`null` when no rule above refuses it, a retired urgency's included. It depends on who reads: `is_default` for the
tenant's default; `in_use` when open chunks carry it and the reader holds `chunk:control`, so naming a `move_to` clears
it; `move_refused` when open chunks carry it and the reader lacks `chunk:control`, which no `move_to` cures. It leaves
out the `config:edit` every retire needs.

Enabling brings a retired urgency back at its standing place in the order. It moves no chunk back and restores no
cleared routine default or chore override. Enabling a live urgency writes nothing.

Every edit, retire, and enable takes `If-Match` on the urgency's `revision`, and the settings' edit on theirs; a stale
one is refused `409`.

## Claim order

A tenant's ready chunks have two orders. **Rank order** is the order an operator sets with the queue's reorder and
reposition writes, and what `GET /api/queue`, `winter hub queue get`, and the board's lists show. **Claim order** is the
order runners are offered work in: the ready chunks grouped by their urgency's place in the set, most urgent group
first, and within a group in rank order. It is worked out on every read from the two, never stored, and changes the
moment either changes: move an urgency in the set, or set a chunk's urgency, and the next peek walks the new order. With
one live urgency, claim order is rank order.

Both runner peeks, `GET` and `POST /api/fleet/queue/peek`, walk claim order, so an urgent chunk ranked last is offered
before a standard chunk ranked first. The positions they return are indexes into the whole tenant's claim order. Runners
of every release get this with no upgrade, because the peek's wire is unchanged.

Hold and pass-over apply to claim order. Under pass-over, the walk steps past a chunk the runner cannot use, one that is
blocked or that the runner cannot work, to the next in claim order, down a group when an urgency is spent. Under hold,
the walk stops at the first chunk it cannot use, or at each project's first when the peek names projects, so an urgent
chunk the runner cannot use holds its project's less urgent work behind it. Chunks whose environment demand exceeds the
runner workspace's claim limit are not offered at all: neither policy stops at them, and they do not hold less demanding
work behind them.

An urgent chunk behind an unfinished prerequisite is not raised, and neither is the prerequisite. Say chunk C is
`urgent` and depends on chunk D, which is `standard` and not done. Under pass-over the runner is offered the first chunk
after C that it can use, and D keeps its place in the standard group. Under hold the runner is offered nothing for C's
project until D finishes. To get C worked sooner, give D the urgency too.

### A runner's next claim

`GET /api/runners/{runner_id}/next-claim` explains, for one runner, what its walk reaches for next. It walks claim order
from what the hub holds of the runner: the projects it serves, its bindings, workspace claim limits, and its latest
capability snapshot. It is the hub's best account, not a promise: the runner peeks with what it holds at that moment,
and the queue can change before it does. A retired or paused runner is answered like any other.

`winter hub runner next <runner_id>` prints the same answer. Each field of the API answers one question:

| Field                        | Answers                                                                                                                      |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `next`                       | Which chunk the runner reaches for next under pass-over; absent when it can use none.                                        |
| `passed`                     | Which chunks of its projects it steps past before `next`, at most twenty, each with its `reason`.                            |
| `reason`                     | Why a chunk was passed: `blocked`, naming its first unfinished `prerequisite` and the `prerequisite_count`, or `ineligible`. |
| `passed_total`               | How many chunks it passes in all, listed or not.                                                                             |
| `unserved`                   | How many chunks ahead of `next` belong to projects the runner does not serve.                                                |
| `if_holding`                 | Which chunk it would reach for under a per-project hold.                                                                     |
| `held_at`                    | Where each served project's hold stops, at a chunk it cannot use, with its project and `reason`.                             |
| `without_repository_targets` | The same account for a runner that prepares at no repository targets; absent from a hub that does not report it.             |
| `excluded`                   | In that account only: how many chunks ahead of its `next` the runner is never offered.                                       |

Both accounts skip chunks whose environment demand exceeds the bound workspace's claim limit; these appear in neither
`passed` nor `held_at`. The target-free account's `excluded` counts those chunks as well as target exclusions. The
fields above assume a runner that prepares at the repository targets a peek names. A runner that does not is never
offered a chunk whose target is a project link's own branch override, so `without_repository_targets` repeats the
account (`next`, `passed`, `passed_total`, `unserved`, `if_holding`, `held_at`) with those chunks skipped; `excluded`
counts them too, and they appear in neither `passed` nor `held_at`. Both accounts are counterfactuals over the same
queue, not predictions of which one the runner will claim under. The board labels each, and shows "not reported by this
hub" when the key is absent.

Each entry names its chunk, graph, project, urgency, and `position` in the whole tenant's claim order. In the worked
example, C appears in `passed` as `blocked` with D as its prerequisite, and `next` is the first chunk after C that the
runner can use.

## The CLI

```text
winter hub urgency create SLUG [--name TEXT] [--color COLOR] [--emoji TEXT | --icon FILE] [--after SLUG | --first]
winter hub urgency list [--include-retired]
winter hub urgency get SLUG
winter hub urgency edit SLUG [--name TEXT] [--color COLOR] [--emoji TEXT | --icon FILE | --clear-mark]
winter hub urgency retire SLUG [--move-to SLUG]
winter hub urgency enable SLUG
winter hub urgency order SLUG...
winter hub urgency position SLUG (--after SLUG | --first)

winter hub settings get [KEY]
winter hub settings set KEY VALUE
winter hub settings unset KEY
winter hub settings changes

winter hub runner next RUNNER
```

`list` prints the urgencies in order, each with its place, name, color, mark, and open-chunk count, the default marked.
`--icon` reads a `.png` or `.webp` file. On `edit`, `--emoji` replaces any icon and `--icon` any emoji. `retire` without
`--move-to`, on an urgency open chunks carry, prints how many and the command to run with `--move-to`:

```console
$ winter hub urgency retire urgent
error: urgency urgent carries 2 open chunks
tip: name where they go: winter hub urgency retire urgent --move-to <SLUG>
```

`runner next` prints the runner's next chunk, then each passed chunk with its position, urgency, and reason, a blocked
one naming its prerequisite and how many more it has. When the hub passed more chunks than it lists, a last line gives
how many more, first under `preparing at repository targets:` and then under `not preparing at repository targets:`,
with the count of chunks never offered. Against a hub that does not report the second account it prints
`not reported by this
hub`. With no usable chunk, a `next` line says so:

```console
$ winter hub runner next rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6T
preparing at repository targets:
next  3  ch_next  urgency=standard
  passed  0  ch_dep  urgency=urgent  blocked by ch_pre (+2 more)
  passed  1  ch_gpu  urgency=-  ineligible
not preparing at repository targets:
  2 ahead never offered at repository targets
  next  5  ch_main  urgency=standard
    passed  1  ch_gpu  urgency=-  ineligible
```

`settings` reads and writes a key as the configuration document spells it under `settings`: `default_urgency` and
`default_graph`. `set KEY VALUE` sends the revision it read as `If-Match`, so a concurrent edit gets `409`.
`unset default_urgency` is refused: every new chunk needs a live default urgency. `default_graph` names the graph work
ingested without one lands on ([graphs.md](./chunk-operations/graphs.md#the-default-graph)); `unset default_graph`
returns it to `default`. `set default_graph NAME` naming a graph no graph has had says the next ingest mints the
packaged triage graph under it, and naming one whose every graph is retired says ingest is refused. `changes` prints the
same rows as `winter hub config changes --kind tenant_settings`.

Each verb takes `--tenant` and `--json`. Reading takes `fleet:view`; every write takes `config:edit`.

| Verb               | Route                                |
| ------------------ | ------------------------------------ |
| `urgency create`   | `POST /api/urgencies`                |
| `urgency list`     | `GET /api/urgencies[?retired=true]`  |
| `urgency get`      | `GET /api/urgencies/{key}`           |
| `urgency edit`     | `PATCH /api/urgencies/{key}`         |
| `urgency retire`   | `POST /api/urgencies/{key}/retire`   |
| `urgency enable`   | `POST /api/urgencies/{key}/enable`   |
| `urgency order`    | `PUT /api/urgencies/order`           |
| `urgency position` | `POST /api/urgencies/order/position` |
| `settings get`     | `GET /api/settings`                  |
| `settings set`     | `PATCH /api/settings`                |
| `settings unset`   | `PATCH /api/settings`                |
| `settings changes` | `GET /api/config/changes`            |
| `runner next`      | `GET /api/runners/{id}/next-claim`   |
