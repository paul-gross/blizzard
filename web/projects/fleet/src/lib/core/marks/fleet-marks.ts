import { InjectionToken, type Signal, signal } from '@angular/core';

import type { KitMarkValue } from '../../kit/kit-mark';

/** What can carry a mark, each looked up by its own id — `runnerHost` by the id of a runner on the host, for a view
 * that knows the runner alone. */
export type MarkOwner = 'graph' | 'node' | 'runner' | 'host' | 'runnerHost';

/** Every mark known, ready to draw, by its owner's id. An owner with no mark, or an unknown one, is absent. */
export type FleetMarks = Readonly<Record<MarkOwner, ReadonlyMap<string, KitMarkValue>>>;

const NONE: ReadonlyMap<string, KitMarkValue> = new Map();

export const NO_FLEET_MARKS: FleetMarks = { graph: NONE, node: NONE, runner: NONE, host: NONE, runnerHost: NONE };

/**
 * The marks of graphs, nodes, runners and hosts. A neutral seam: the hub app provides it from its own reads, and an app
 * that provides nothing (the runner's) shows every name as text.
 */
export const FLEET_MARKS = new InjectionToken<Signal<FleetMarks>>('fleet.FLEET_MARKS', {
  providedIn: 'root',
  factory: () => signal(NO_FLEET_MARKS).asReadonly(),
});
