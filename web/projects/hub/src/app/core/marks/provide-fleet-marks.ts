import { type Provider, computed } from '@angular/core';

import { FLEET_MARKS } from 'fleet/shell';
import { injectHostMarksQuery } from '../hosts.query';
import { injectRunnerMarksQuery } from '../runners.query';
import { fleetMarks, type HeldMarks, markIconDigests } from './marks.model';
import { injectGraphMarksQuery, injectMarkIconUrls } from './marks.query';

/** The hub app's marks — graphs' and nodes' from their own read, runners' and hosts' off the registries, and each
 * distinct image read once. A retired runner or host is in neither registry read, so it shows its name. */
export function provideFleetMarks(): Provider {
  return {
    provide: FLEET_MARKS,
    useFactory: () => {
      const graphs = injectGraphMarksQuery();
      const runners = injectRunnerMarksQuery();
      const hosts = injectHostMarksQuery();
      const held = computed<HeldMarks>(() => ({
        graphs: graphs.data()?.graphs ?? [],
        done: graphs.data()?.done ?? [],
        stopped: graphs.data()?.stopped ?? [],
        nodes: graphs.data()?.nodes ?? [],
        runners: runners.data() ?? [],
        hosts: hosts.data() ?? [],
      }));
      const iconUrls = injectMarkIconUrls(() => markIconDigests(held()));
      return computed(() => fleetMarks(held(), iconUrls()));
    },
  };
}
