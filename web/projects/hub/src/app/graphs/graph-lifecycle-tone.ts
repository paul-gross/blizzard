import { type Unknown, openLookup } from 'fleet/core';
import { type Tone } from 'fleet/kit';

import { lifecycleTone } from '../core/lifecycle-tone';
import type { GraphLifecycle } from './graph.domain';

const toneByLifecycle = openLookup<Exclude<GraphLifecycle, Unknown>, Tone>(
  {
    effective: lifecycleTone(false),
    superseded: 'idle',
    retired: lifecycleTone(true),
  },
  () => 'idle',
);

/**
 * A graph version's `lifecycle` → badge {@link Tone}. `effective` and `retired` come from
 * {@link lifecycleTone}; `superseded`, and a lifecycle this build does not know, reuse `idle`'s dim.
 */
export function graphLifecycleTone(lifecycle: GraphLifecycle): Tone {
  return typeof lifecycle === 'string' ? toneByLifecycle(lifecycle) : 'idle';
}
