# Retiring and re-enabling graphs

Retiring brakes which graph a name resolves to; it stops no work. A graph carries no chunk, claim, or live worker, and a
chunk pinned to a retired graph runs it to completion. Only new resolution by name is blocked: the ingest default-graph
pin and a cross-graph migration's `graph:<name>` judgement target resolve to the newest non-retired graph of the name,
skipping retired graph_ids.

## The controls

`winter hub graph list`, `graph retire <graph_id>`, and `graph enable <graph_id>` — or the board graph explorer's
Retire/Re-enable buttons and lifecycle badge — are the retirement controls. Retire appends a `graph.retired` fact, and
`graph enable` reverses it with `graph.enabled`: the toggle is reversible, every flip is an append-only audit trail, and
the graph's immutable row is untouched either way. The other graph-level lifecycle control,
`winter hub graph
follow-latest`, is owned by [migration.md](./migration.md).

## A name with nothing left to resolve

Retiring every graph ever minted under a name — the default graph included — leaves resolution nothing: an ingest that
would lazily mint a fresh packaged-default copy refuses `503 default-graph-retired`, naming the `default_graph` setting,
since a fresh mint would silently undo the retire — including across a hub restart. A cross-graph migration choice
naming an all-retired target hits the same nothing-to-resolve refusal when a chunk takes it. Clear an all-retired name
by re-enabling a retired version or minting a new graph under it. For the default graph, pointing the tenant's
`default_graph` setting at another name clears it too.

## The default graph

Work ingested without a graph — `winter hub chunk ingest`, a work source's new item, and an accepted garden proposal —
lands on the graph the tenant's `default_graph` setting names, `default` unless the tenant names another:

```text
winter hub settings get default_graph
winter hub settings set default_graph NAME
winter hub settings unset default_graph
```

The setting is a name, not a reference to a stored graph:

- **A graph of the name is enabled.** Ingest uses the newest enabled one.
- **No graph ever had the name.** The next ingest mints the packaged triage graph under it, once, even when two ingests
  race. `settings set` accepts the name and says so.
- **Every graph of the name is retired.** Ingest refuses `503 default-graph-retired`, as
  [above](#a-name-with-nothing-left-to-resolve).

Changing the setting moves no chunk; it decides only where work lands from then on. `winter hub graph sync` reconciles
the packaged triage graph under the name configured when it runs, so a sync never adds a second default graph beside it.
Two cases follow from that:

- **The name is another packaged graph's**, such as `bas-hwf`. The sync leaves that graph as packaged and does not
  reconcile the triage graph.
- **The name is a graph you minted or customized.** The sync mints the packaged triage graph as the newest of that name,
  and ingest lands on it from then on. To return to yours, retire the sync's mint with `winter hub graph retire`; later
  syncs mint nothing while the packaged triage graph is unchanged.

A new tenant starts on `default`, the packaged triage graph's own name. A tenant that minted the triage graph under its
former name, `default-delivery`, before the setting existed keeps that name: the upgrade sets `default_graph` to it, and
the tenant keeps its graph, customizations, and retirements until someone changes the setting
([upgrade.md](../../upgrade.md#the-default-graph-is-a-tenant-setting)). The setting is also the configuration document's
`settings.default_graph` ([config-documents.md](../config-documents.md)).
