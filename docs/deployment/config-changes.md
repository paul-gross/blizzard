# Configuration changes

Every committed write to a stored forge, work source, repository, secret, credential, project, project link, scope,
routine, urgency, the urgency order, or the tenant's settings appends one row to the hub's change log, in the same
transaction as the write. A write that changes nothing appends nothing.

This is the tenant configuration log. Hub-wide operational settings have their own
[settings history](./hub-settings.md#documents-and-history) and are not included here.

## Reading the log

```bash
winter hub config changes
winter hub config changes --kind work_source --key blizzard --all
winter hub config changes --kind forge --key github
```

Rows come newest first. Each carries the acting user, the door, the kind and key of the record, the record's revision
after the change, the operation, and the fields that changed. Without `--all` the verb prints the newest page; `--kind`
is `forge`, `work_source`, `repository`, `secret`, `credential`, `scope`, `routine`, `project`, `urgency`,
`urgency_order`, or `tenant_settings`, and `--key` narrows to one record — a scope's slug, a routine's slug, a
project's, work source's or repository's or credential's id or slug, or an urgency's id. `--json` prints the raw rows.

A forge's, a project's, a work source's, a repository's and a credential's rows are keyed by id, as are a project link's
rows by the linked record's id, so they follow the record across slug changes; each row carries the record's current
slug as `record_label`, which the listing shows. A row's recorded fields stay as written: a slug edit lists the old and
new slug. For a changed `forge` field, `old` and `new` remain the stored forge ids. `old_label` and `new_label` give the
current slug and display name of each referenced forge; the board shows those labels in its revisions view. Historical
address field names remain as originally recorded.

Over HTTP the same log is `GET /api/config/changes?record_kind=&record_key=&project=&before=&limit=`, newest first, at
most 200 rows a page. Pass the response's `next_before` as `before` to read the next page; it is `null` on the last.
`project` keeps that project's changes and the tenant-wide ones. The response's `total` counts every change the filters
select, whatever `before`. Each row's `actor_name` is the actor's display name, or their username, and is null when the
actor is not a user. Reading needs `fleet:view` in any project, or across the tenant. Someone who holds it in some
projects only reads and counts the changes to those projects' own records and links, never a tenant-wide one, and a
`record_key` naming a record they cannot see answers as one naming none.

The board's Setup page has a Changes tab that reads the same log as a feed, newest first, under day headings, and shows
the log's total as the tab's count. Each change names its record, operation, author by name and door, and lists each
field as old → new; a long list folds behind "+N more". Kind, Actor, Door and Operation filter the feed: Kind filters on
the hub, while Actor, Door and Operation filter only the changes already loaded, and the footer says so. Older changes
load as you scroll, with "Load older" as a fallback. A link to one change pages back to it and highlights it; the feed
notes a change that is not among those it loaded.

## Operations

| Operation | Written when                 | Fields listed                                      |
| --------- | ---------------------------- | -------------------------------------------------- |
| `create`  | A record is stored           | Every set field, each against an old value of null |
| `edit`    | A record's fields change     | Only the fields whose values changed               |
| `retire`  | A record is retired          | `retired`, from false to true                      |
| `enable`  | A retired record is enabled  | `retired`, from true to false                      |
| `replace` | A secret's value is replaced | None                                               |

An urgency's rows are keyed by its id. A retire that moves open chunks lists `move_to`, the urgency they moved to by
slug, and `moved_chunks`, how many moved, beside `retired`. A reorder is an `edit` row of kind `urgency_order`, keyed by
the tenant's id, whose `order` field lists the live order by slug before and after. The tenant's settings are one record
of kind `tenant_settings`, keyed by the tenant's id, and list `default_urgency` by slug; a new tenant's `create` rows
for its `standard` urgency and its settings come from the door of the call that created it, and those
`winter-fleet hub migrate` writes for a tenant that predates urgencies from the `migration` door. None of these rows
names a project. [urgencies.md](./urgencies.md) owns the records. A routine's row lists its default urgency as
`default_urgency_id`, and a cadence's row each chore's override as its `urgency_id`, by the urgency's id.

A routine's scope link or unlink is an `edit` whose changed field is `scopes`. A secret's value never appears in a row,
so a secret's `create` and `replace` list no fields. A secret's `retire` and `enable` record the secret's unchanged
revision, because only a replace moves it.

## Doors

The door names where the write came from: `cli` for `winter hub` verbs, `board` for the web board, and `api` for any
other client. A client may claim only `cli` or `board`; every other value, or none, is recorded as `api`. `apply` and
`migration` are reserved for the hub's own use and are never accepted from a caller.

`winter hub config apply` writes `apply` rows, and every row one apply writes shares an `apply_id`, so one apply reads
back as one group. [Configuration documents](./config-documents.md) owns what an apply writes.
`winter-fleet hub config
import-legacy` writes `migration` rows for the records it carries over from a file-configured
hub.
