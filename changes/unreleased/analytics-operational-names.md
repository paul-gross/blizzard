---
kind: added
surfaces: [http-api, wire, cli]
---

Outcome and duration rows now name their graph and node, as spend rows already do: `graph_name` and `node_name` on
`/api/analytics/durations/nodes` and `/api/analytics/outcomes/nodes`, and `graph_name` on
`/api/analytics/durations/graphs`, null where an id no longer resolves. All three routes take `by_name`, folding every
version of a graph into one row per name: a folded duration averages its summed seconds over its summed steps, and a
folded outcome sums each choice and the attempt failures under the node id `<graph_name>/<node_name>`.
`blizzard hub analytics summary` gains `--by-name` for `counts-nodes`, `spend-nodes`, `spend-graphs`, `durations-nodes`,
`durations-graphs` and `outcomes-nodes`, and its duration and outcome listings print the names beside each id.
