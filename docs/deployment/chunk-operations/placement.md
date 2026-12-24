# Placing a chunk in the ready queue or the backlog

A chunk resting in the ready queue or the backlog can be moved to a new place in that list, named relative to the chunks
around it. Each list is the whole tenant's, every project's chunks ranked together, so a place is always counted over
the whole list. A move never moves a chunk between the two lists, and no other chunk changes its order.

## The five forms

`winter hub queue move CHUNK_ID` and `winter hub backlog move CHUNK_ID` take exactly one form:

| Form                     | Where the chunk lands                                                                                 |
| ------------------------ | ----------------------------------------------------------------------------------------------------- |
| `--front`                | First in the list.                                                                                    |
| `--after CHUNK`          | Right after `CHUNK`.                                                                                  |
| `--before CHUNK`         | Right before `CHUNK`.                                                                                 |
| `--between AFTER BEFORE` | Somewhere between `AFTER` and `BEFORE`. They need not be neighbours; chunks ranked between them stay. |
| `--gap LEFT RIGHT`       | Between `LEFT` and `RIGHT`, which must be neighbours. `-` as `LEFT` is the front, as `RIGHT` the end. |

Naming no form, or more than one, is refused before anything is sent. On success the command prints the whole-list
position the chunk landed at and its neighbours, for example `moved c-7 to position 2 (after c-3, before c-9)`.

`--between` suits a place picked from a partial view, such as one project's chunks: the chunk lands inside the bounds
whatever other chunks rank between them. `--gap` suits a place picked from the whole list: it lands exactly where you
saw the gap, or not at all.

## Refusals

Every refusal moves nothing:

- a chunk named, the moving one or an anchor, is not in that list — in the other list, or neither;
- the moving chunk is named as its own anchor;
- one chunk is named as both bounds of `--between` or `--gap`;
- `--between`'s `BEFORE` ranks ahead of `AFTER`;
- `--gap`'s `LEFT` and `RIGHT` are no longer neighbours, with the moving chunk set aside — another chunk moved into the
  gap, or an edge chunk left the list, since you read it. An edge chunk that left the list is refused as not in the
  list.

A refusal that depends on the list as it stands — reversed bounds, a stale gap, a chunk no longer in the list — means
your view is out of date. Read the list again with `winter hub queue get` or `winter hub backlog get` and choose the
place afresh; do not resend the same form.

Every refusal of an option form is shown in the hub's own words, followed by the placement operation and that the
options need a hub that serves it. The suffix appears on a current hub's refusal too, a stale gap included, so it does
not mean your hub is too old. Against a hub without the placement routes, upgrade the hub.

## Routes

`POST /api/queue/placement` and `POST /api/backlog/placement` need the `queue:reorder` permission
([../tenants.md](../tenants.md)) and take `{"chunk_id": "...", "placement": {...}}`. `placement` names its form by
`kind` and carries only that form's fields; any other field is refused `422`. Reading either list needs only
`fleet:view`.

| `kind`    | Fields                                                                                    |
| --------- | ----------------------------------------------------------------------------------------- |
| `front`   | none                                                                                      |
| `after`   | `anchor_chunk_id`                                                                         |
| `before`  | `anchor_chunk_id`                                                                         |
| `between` | `after_chunk_id`, `before_chunk_id`                                                       |
| `gap`     | `after_chunk_id`, `before_chunk_id` — either `null` for the head or the tail respectively |

Each answers with the list's whole order, every chunk with its position. Each refusal is a typed problem:

| Refusal                            | Status | Problem type                                      |
| ---------------------------------- | ------ | ------------------------------------------------- |
| A named chunk is not in the list   | 409    | `urn:blizzard:problem:not-in-list`                |
| Bounds rank in the reverse order   | 409    | `urn:blizzard:problem:placement-bounds-reversed`  |
| Gap edges are no longer neighbours | 409    | `urn:blizzard:problem:placement-gap-not-adjacent` |
| The moving chunk is its own anchor | 422    | `urn:blizzard:problem:self-anchored-move`         |
| One chunk named as both bounds     | 422    | `urn:blizzard:problem:equal-placement-bounds`     |

The `POST /api/queue/position` and `POST /api/backlog/position` routes still take `after_chunk_id`, `null` for the
front, and answer as before.

## The removed numeric form

`queue move CHUNK_ID POSITION` and `backlog move CHUNK_ID POSITION` no longer exist: a numeric `POSITION` is refused
with exit code 2 before anything is sent. The index counted the list with `CHUNK_ID` left out. Replace `POSITION 0` with
`--front`, and any other index `N` with `--after` the chunk at index `N - 1` of the list with `CHUNK_ID` left out.
