import { SECOND_UNITS } from './hub-settings-spec.model';
import type { SettingGroupSpec, SettingKind } from './hub-settings-spec.model';

const INTERVAL: SettingKind = { type: 'number', integer: true, min: 1, base: 'seconds', units: SECOND_UNITS };

export const SWEEP_SETTING_GROUP: SettingGroupSpec = {
  id: 'sweeps',
  title: 'Background sweeps',
  intro: 'How often the hub checks for work. Shorter intervals reduce delays but increase the load on the hub.',
  settings: [
    {
      key: 'sweeps.event_derivation.interval_seconds',
      title: 'Transcript events',
      prose: 'How often the hub derives events from new or changed transcript segments.',
      kind: INTERVAL,
    },
    {
      key: 'sweeps.close_drain.interval_seconds',
      title: 'Work item closure',
      prose: 'How often the hub attempts pending closures. This also sets the first retry delay.',
      kind: INTERVAL,
    },
    {
      key: 'sweeps.tenant_teardown.interval_seconds',
      title: 'Tenant deletion',
      prose: 'How often the hub runs another batch of work for each tenant being deleted.',
      kind: INTERVAL,
    },
    {
      key: 'sweeps.cadence.interval_seconds',
      title: 'Errand schedules',
      prose: 'How often the hub checks which scheduled errands are due.',
      kind: INTERVAL,
    },
  ],
};
