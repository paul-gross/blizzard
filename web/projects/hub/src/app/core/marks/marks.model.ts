import type { FleetMarks, KitMarkValue } from 'fleet/shell';

import type { GraphMarks, Mark, MarkedHost, MarkedOwner } from './mark.domain';

/** Every mark the hub's reads carry. */
export interface HeldMarks extends GraphMarks {
  readonly runners: readonly MarkedOwner[];
  readonly hosts: readonly MarkedHost[];
}

/** The digest of each distinct image among the marks. */
export function markIconDigests({ graphs, done, stopped, nodes, runners, hosts }: HeldMarks): readonly string[] {
  return [...new Set([...graphs, ...done, ...stopped, ...nodes, ...runners, ...hosts].flatMap(({ mark }) => (mark.iconDigest === null ? [] : [mark.iconDigest])))];
}

/** The marks ready to draw, by owner. An image not read yet has no URL, so its owner shows its name. */
export function fleetMarks(held: HeldMarks, iconUrls: Readonly<Record<string, string | undefined>>): FleetMarks {
  const drawn = ({ emoji, iconDigest }: Mark): KitMarkValue => ({
    emoji,
    iconUrl: iconDigest === null ? null : (iconUrls[iconDigest] ?? null),
  });
  const byId = (owners: readonly MarkedOwner[]) => new Map(owners.map(({ id, mark }) => [id, drawn(mark)]));
  return {
    graph: byId(held.graphs),
    done: byId(held.done),
    stopped: byId(held.stopped),
    node: byId(held.nodes),
    runner: byId(held.runners),
    host: byId(held.hosts),
    runnerHost: new Map(held.hosts.flatMap(({ runnerIds, mark }) => runnerIds.map((id) => [id, drawn(mark)] as const))),
  };
}
