import { InjectionToken, type Signal, signal } from '@angular/core';

import type { KitMarkValue } from '../../kit/kit-mark';

/** What can carry a mark, graph ends looked up by graph id — `runnerHost` by the id of a runner on the host, for a view
 * that knows the runner alone. */
export type MarkOwner = 'graph' | 'done' | 'stopped' | 'node' | 'runner' | 'host' | 'runnerHost';

/** Every mark known, ready to draw, by its owner's id. An owner with no mark, or an unknown one, is absent. */
export type FleetMarks = Readonly<Record<MarkOwner, ReadonlyMap<string, KitMarkValue>>>;

const NONE: ReadonlyMap<string, KitMarkValue> = new Map();

export const NO_FLEET_MARKS: FleetMarks = { graph: NONE, done: NONE, stopped: NONE, node: NONE, runner: NONE, host: NONE, runnerHost: NONE };

/** The marks of graphs, nodes, runners and hosts, as they stand now. No owner has a mark until this is provided. */
export const FLEET_MARKS = new InjectionToken<Signal<FleetMarks>>('fleet.FLEET_MARKS', {
  providedIn: 'root',
  factory: () => signal(NO_FLEET_MARKS).asReadonly(),
});
