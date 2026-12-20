# OpenCode 2.4.5 supplements

This directory carries no `manifest.json`, so it is not an admitted corpus: each file pins the facts one OpenCode 2
reader takes from 2.4.5.

## Price catalog

What OpenCode 2.4.5 keeps in its own store for pricing a model, which the OpenCode 2 price catalog reads.

- `models_catalog_row.json` — the `value` of the `kv` row `models-dev:v4:catalog`, trimmed to the `cost` of three
  `openai` models: `gpt-6.1-terra`, `gpt-6.2-astra`, and `gpt-6.2-sol`. `updatedAt` and `digest` are verbatim; the
  digest no longer matches the trimmed `body`.

Version-bound facts, each a change from [2.4.1](../2.4.1/README.md#price-catalog) or a confirmation of one of its facts:

- The catalog row's key is `models-dev:v4:catalog`; no `models-dev:v3:catalog` row remains. A
  `models-dev:v4:catalog:meta` row sits beside it and is not read.
- The store's location, the `value` shape `{updatedAt, digest, body}` with a JSON-encoded string `body`, and the
  `cost.text` shape, TTL-keyed `cache.write` included, are unchanged.
