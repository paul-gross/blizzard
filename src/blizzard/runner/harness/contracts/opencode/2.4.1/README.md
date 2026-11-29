# OpenCode 2.4.1 supplements

This directory carries no `manifest.json`, so it is not an admitted corpus: each file pins the facts one OpenCode 2
reader takes from 2.4.1.

## Price catalog

What OpenCode 2.4.1 keeps in its own store for pricing a model, which the OpenCode 2 price catalog reads.

- `models_catalog_row.json` — the `value` of the `kv` row `models-dev:v3:catalog`, trimmed to the `cost` of three
  `openai` models: `gpt-6-astra`, `gpt-6.1-sol`, and `gpt-6.1-terra`. `updatedAt` and `digest` are verbatim; the digest
  no longer matches the trimmed `body`.

Version-bound facts, each a change from [2.2.6](../2.2.6/README.md#price-catalog) or a confirmation of one of its facts:

- The catalog row's key is `models-dev:v3:catalog`; no `models-dev:v2:catalog` row remains. A
  `models-dev:v3:catalog:meta` row sits beside it and is not read.
- The store's location, the `kv` columns, and the `value` shape `{updatedAt, digest, body}` with a JSON-encoded string
  `body` are unchanged.
- `cost.text` keeps the 2.2.6 shape. The `openai` models' `cache.write` is now a map keyed by TTL (`30m`, `12h`), so a
  step that wrote cache tokens cannot be priced; OpenAI steps report a cache write of `0`.
- `multipliers` gains a `not` condition (`region`); multipliers are not read.
