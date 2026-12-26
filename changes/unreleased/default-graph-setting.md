---
kind: added
surfaces: [http-api, wire, config, store, cli]
upgrade-guide: the-default-graph-is-a-tenant-setting
---

A tenant setting, `default_graph`, names the graph that work ingested without one lands on — chunk ingest, a work
source's new item, and an accepted garden proposal. `winter hub settings get`, `set` and `unset`, `GET` and
`PATCH /api/settings`, and the configuration document's `settings` section carry it; `unset` returns it to `default`.
The packaged triage graph is now named `default`, and a new tenant starts on it. The name need not be any graph's: the
next ingest mints the packaged triage graph under a name no graph has had, and `settings set` says so. Ingest refuses
`default-graph-retired`, naming the setting, while every graph of the name is retired. `winter hub graph sync`
reconciles the packaged triage graph under the configured name, so it never adds a second default graph; a name that is
another packaged graph's leaves that graph as packaged. Changing the setting moves no chunk. The hub store's upgrade
sets `default_graph` to `default-delivery` for each tenant that has ever minted a graph of that name, so it keeps
ingesting onto that graph, with its customizations and retirements; no stored graph is renamed.
`GET /api/config/export/complete` exports the whole configuration document, `settings.default_graph` included, and
`winter hub config export` reads it; `GET /api/config/export/full` and `GET /api/config/export` are unchanged and leave
the field out.
