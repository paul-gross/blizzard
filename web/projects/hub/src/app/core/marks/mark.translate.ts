// bzh:frontend-domain-boundary — the one place the marks on the wire are read.
import type { GraphMarksView, HostRegistryView, MarkView, RunnerRegistryView } from 'fleet/shell';

import type { GraphMarks, Mark, MarkedHost, MarkedOwner } from './mark.domain';

function fromMarkView(wire: MarkView): Mark {
  return { emoji: wire.emoji, iconDigest: wire.icon_digest };
}

export function fromGraphMarksView(wire: GraphMarksView): GraphMarks {
  const ends = (name: 'done' | 'stopped') => (wire.ends ?? [])
    .filter(({ end }) => end === name)
    .map(({ graph_id, mark }) => ({ id: graph_id, mark: fromMarkView(mark) }));
  return {
    done: ends('done'),
    stopped: ends('stopped'),
    graphs: wire.graphs.map((graph) => ({ id: graph.graph_id, mark: fromMarkView(graph.mark) })),
    nodes: wire.nodes.map((node) => ({ id: node.node_id, mark: fromMarkView(node.mark) })),
  };
}

/** The marked runners of the registry; one whose hub predates marks carries none. */
export function markedRunners(rows: readonly RunnerRegistryView[]): readonly MarkedOwner[] {
  return rows.flatMap((row) => (row.mark ? [{ id: row.runner_id, mark: fromMarkView(row.mark) }] : []));
}

/** The marked hosts of the registry, each with the runners it lists. */
export function markedHosts(rows: readonly HostRegistryView[]): readonly MarkedHost[] {
  return rows.flatMap((row) =>
    row.mark ? [{ id: row.host_id, runnerIds: [...(row.runner_ids ?? [])], mark: fromMarkView(row.mark) }] : [],
  );
}
