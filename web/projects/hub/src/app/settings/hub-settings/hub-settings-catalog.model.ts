// What each hub setting means to an operator: its title, prose, and control. The hub's settings read carries each
// key's value and default but not how to edit it, so the control is declared here beside the prose that explains it.

import { BYTE_UNITS, SECOND_UNITS } from './hub-settings-spec.model';
import type { SettingGroupSpec, SettingKind, SettingSpec } from './hub-settings-spec.model';

export { BYTE_UNITS, SECOND_UNITS } from './hub-settings-spec.model';
export type { SettingChoice, SettingGroupSpec, SettingKind, SettingSpec, SettingUnit } from './hub-settings-spec.model';

const seconds = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'seconds', units: SECOND_UNITS });
const bytes = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'bytes', units: BYTE_UNITS });
const count = (min: number, base: string): SettingKind => ({ type: 'number', integer: true, min, base });

const WARN_ENFORCE = (subject: string): SettingKind => ({
  type: 'enum',
  choices: [
    { value: 'warn', label: 'Warn', description: `When the ${subject} fails, the hub records it in its log and accepts the work anyway.` },
    { value: 'enforce', label: 'Enforce', description: `When the ${subject} fails, the hub turns the work away.` },
  ],
});

/** Every settable hub key, grouped by what an operator is doing when they reach for it. */
export const HUB_SETTING_GROUPS: readonly SettingGroupSpec[] = [
  {
    id: 'work-checks',
    title: 'Checks on submitted work',
    intro:
      'Two separate checks the hub makes when a runner hands in work on a chunk. Both start out only warning, so ' +
      'you can see in the hub log how often they would fail before you let them turn work away.',
    settings: [
      {
        key: 'route_token_mode',
        title: 'Runner claim check',
        prose:
          'Checks that work on a chunk comes from the runner holding its claim, carrying the token the hub issued ' +
          'with that claim. Under Warn a missing or wrong token is only logged. Under Enforce the work is turned ' +
          'away before anything is saved.',
        kind: WARN_ENFORCE('claim check'),
      },
      {
        key: 'produces_mode',
        title: 'Expected results check',
        prose:
          'Checks that a submission includes every result the current step of the chunk is expected to deliver, ' +
          'either attached directly by the runner or included in a commit. Under Enforce, a submission that is ' +
          'missing a result is turned away and the runner is told which ones are missing.',
        kind: WARN_ENFORCE('expected results check'),
      },
    ],
  },
  {
    id: 'sweeps',
    title: 'Background sweeps',
    intro: 'How often the hub checks for work. Shorter intervals reduce delays but increase the load on the hub.',
    settings: [
      {
        key: 'sweeps.event_derivation.interval_seconds',
        title: 'Transcript events',
        prose: 'How often the hub derives events from new or changed transcript segments.',
        kind: seconds(1),
      },
      {
        key: 'sweeps.close_drain.interval_seconds',
        title: 'Work item closure',
        prose: 'How often the hub attempts pending closures. This also sets the first retry delay.',
        kind: seconds(1),
      },
      {
        key: 'sweeps.tenant_teardown.interval_seconds',
        title: 'Tenant deletion',
        prose: 'How often the hub runs another batch of work for each tenant being deleted.',
        kind: seconds(1),
      },
      {
        key: 'sweeps.cadence.interval_seconds',
        title: 'Errand schedules',
        prose: 'How often the hub checks which scheduled errands are due.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'forge',
    title: 'Forge integration',
    intro:
      'How the hub works with the forges your work items come from, such as GitHub: picking up their status and ' +
      'closing items there.',
    settings: [
      {
        key: 'annotation_interval_seconds',
        title: 'Forge status refresh interval',
        prose:
          'How often the hub checks the forge for changes to work items, for projects whose work source shows forge ' +
          'status. A shorter interval shows changes sooner but makes more requests to the forge.',
        kind: seconds(1),
      },
      {
        key: 'close_forge_writes_enabled',
        title: 'Close items on the forge',
        prose:
          'Whether the hub may close issues and other items on the forge when the related work is closed. Turn this ' +
          'off on any hub that is not your main one, such as a staging or test copy, so it cannot close real items. ' +
          "Work items kept only in the hub are not affected.",
        kind: { type: 'bool', on: 'Hub may close forge items', off: 'Hub leaves forge items open' },
      },
    ],
  },
  {
    id: 'actions',
    title: 'Hub actions',
    intro: 'Limits on the work the hub carries out itself, rather than through a runner.',
    settings: [
      {
        key: 'action_pass_seconds',
        title: 'Hub action time limit',
        prose:
          'The longest the hub spends on one round of its own actions. A round that runs over is stopped, with a ' +
          'further 30 seconds allowed for it to wrap up. A change already being saved is always allowed to finish, ' +
          'so the limit never leaves a change half saved.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'node-defaults',
    title: 'Graph node defaults',
    intro:
      'What a hub step in a workflow falls back to when its graph sets no value of its own. A value the graph sets ' +
      'always wins. Changes reach work already in flight on its next turn.',
    settings: [
      {
        key: 'node_defaults.bounce_cap',
        title: 'Bounce limit',
        prose:
          'How many times work may be sent back from a hub step before the chunk is handed to a person. A higher ' +
          'limit allows more retries; a lower one asks for help sooner.',
        kind: count(1, 'bounces'),
      },
      {
        key: 'node_defaults.poll_interval_seconds',
        title: 'Check interval',
        prose:
          'How often the hub checks again on a hub step that is waiting, such as one waiting for checks to pass. ' +
          'Checking less often spends less of the forge request budget.',
        kind: seconds(1),
      },
      {
        key: 'node_defaults.poll_timeout_seconds',
        title: 'Waiting time limit',
        prose:
          'How long a hub step may keep waiting before the hub makes one last check and gives up on it. Set this ' +
          'longer than your slowest checks usually take.',
        kind: seconds(1),
      },
      {
        key: 'node_defaults.stuck_after',
        title: 'Stuck after',
        prose:
          'How many turns in a row a hub step may run out of time before it is handed to a person as stuck. A turn ' +
          'interrupted by a restart does not count.',
        kind: count(1, 'turns'),
      },
      {
        key: 'node_defaults.park_poll_floor_seconds',
        title: 'Parked check interval',
        prose:
          'The least time between checks on a change that is waiting for someone to merge it, however often its ' +
          'step checks otherwise. A longer interval spends less of the forge request budget on parked changes.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'fleet-presence',
    title: 'Fleet presence',
    intro: 'How the hub decides whether runners and hosts are connected.',
    settings: [
      {
        key: 'runner_offline_after_seconds',
        title: 'Runner offline cutoff',
        prose:
          'How long the hub waits after last hearing from a runner or host before showing it as offline. When it ' +
          'is next heard from after that, it counts as reconnecting. Set this longer than the gaps between check-ins ' +
          'your runners and hosts actually have, or they will appear to drop off and reconnect.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'sessions',
    title: 'Sign-in sessions',
    intro:
      'How long a person stays signed in to the hub. A change applies to sessions already signed in, so ' +
      'shortening either length can sign people out on their next request.',
    settings: [
      {
        key: 'auth.session_idle_seconds',
        title: 'Sign out after inactivity',
        prose:
          'How long a signed-in person can go without using the hub before they have to sign in again. Each use ' +
          'restarts this window.',
        kind: seconds(1),
      },
      {
        key: 'auth.session_max_age_seconds',
        title: 'Longest sign-in',
        prose:
          'How long a sign-in lasts at most, however active the person is. After this they have to sign in again. ' +
          'The browser also forgets the sign-in after this long.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'sign-in',
    title: 'Sign-in protection',
    intro:
      'Limits how quickly sign-in can be attempted from any one network address. Each address gets a small ' +
      'allowance of attempts that slowly refills. The allowances are kept in memory, so restarting the hub resets them.',
    settings: [
      {
        key: 'auth.login_throttle.enabled',
        title: 'Limit sign-in attempts',
        prose: 'Whether sign-in attempts from each network address are limited at all.',
        kind: { type: 'bool', on: 'Limit on', off: 'Limit off' },
      },
      {
        key: 'auth.login_throttle.capacity',
        title: 'Attempts before slowing down',
        prose:
          'How many sign-in attempts one address can make in quick succession before it has to wait. Raise this if ' +
          'many people sign in from the same office network or VPN.',
        kind: count(1, 'attempts'),
      },
      {
        key: 'auth.login_throttle.refill_seconds',
        title: 'Time to regain an attempt',
        prose:
          'How long an address waits to get back one attempt. Attempts come back steadily at this pace, up to the ' +
          'number allowed in quick succession.',
        kind: { type: 'number', integer: false, min: Number.MIN_VALUE, base: 'seconds' },
      },
    ],
  },
  {
    id: 'transcripts',
    title: 'Transcript storage limits',
    intro:
      'Caps on the agent conversation transcripts that runners send to the hub. Anything that would go over a cap ' +
      'is not stored, so these settings control how much disk space transcripts can use.',
    settings: [
      {
        key: 'transcripts.record_max_bytes',
        title: 'Largest single entry',
        prose:
          'The largest single transcript entry a runner may send. This is a safety net against a faulty runner ' +
          'rather than a day-to-day limit. An entry over it is dropped in full.',
        kind: bytes(1),
      },
      {
        key: 'transcripts.chunk_budget_max_bytes',
        title: 'Limit per chunk',
        prose:
          'The most transcript data kept for one chunk across all of its sessions. Once a chunk reaches it, further ' +
          'transcript entries for that chunk are not stored.',
        kind: bytes(1),
      },
      {
        key: 'transcripts.runner_daily_rate_max_bytes',
        title: 'Daily limit per runner',
        prose:
          'The most transcript data one runner may send in any 24-hour period. Entries over the limit are not stored ' +
          'until enough time has passed.',
        kind: bytes(1),
      },
    ],
  },
  {
    id: 'egress',
    title: 'Analytics export',
    intro:
      'The hub can export finished steps, usage, and transcript events as files for an analytics tool to load. ' +
      "Export only runs when an export folder is set in the hub's configuration file. These settings adjust it once it is on.",
    settings: [
      {
        key: 'egress.datasets',
        title: 'Exported data',
        prose: 'Which kinds of data the export includes. Choose at least one.',
        kind: {
          type: 'set',
          choices: [
            { value: 'steps', label: 'Steps', description: 'Steps that have finished.' },
            { value: 'invocations', label: 'Usage', description: 'Records of agent usage.' },
            { value: 'events', label: 'Events', description: 'Events picked out of agent transcripts.' },
          ],
        },
      },
      {
        key: 'egress.extractor_versions',
        title: 'Event versions',
        prose:
          'The hub has improved how it picks events out of transcripts over time. This chooses which versions of ' +
          'that event data are exported.',
        kind: {
          type: 'enum',
          choices: [
            { value: 'current', label: 'Current', description: 'Only events from the current version.' },
            { value: 'all', label: 'All', description: 'Events from every version the hub has kept.' },
          ],
        },
      },
      {
        key: 'egress.sweep_seconds',
        title: 'Export interval',
        prose: 'How often the hub exports new data.',
        kind: seconds(1),
      },
      {
        key: 'egress.settle_seconds',
        title: 'Waiting time before export',
        prose:
          'How long a finished step or usage record waits before it is exported. Set 0 to export right away. A short ' +
          'wait gives late information time to arrive first.',
        kind: seconds(0),
      },
      {
        key: 'egress.batch_limit',
        title: 'Rows per read',
        prose: 'The most rows the export reads from the hub database at a time.',
        kind: count(1, 'rows'),
      },
      {
        key: 'egress.max_rows_per_file',
        title: 'Rows per file',
        prose: 'The most rows in one export file. Larger exports are split across several files.',
        kind: count(1, 'rows'),
      },
      {
        key: 'egress.min_free_bytes',
        title: 'Minimum free disk space',
        prose:
          'The free space to keep on the disk holding the export folder. An export that would go below it is ' +
          'stopped and reported as a failure rather than filling the disk. Set 0 to turn this check off.',
        kind: bytes(0),
      },
      {
        key: 'egress.backfill_max_window',
        title: 'Longest catch-up period',
        prose:
          'The longest span of past time a single request to export older data may cover. A longer request is ' +
          'refused rather than split up.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'tracing',
    title: 'Trace export',
    intro:
      'The hub can send traces of fleet activity to a monitoring service using OpenTelemetry. This only happens ' +
      'when the standard OpenTelemetry endpoint (OTEL_EXPORTER_OTLP_TRACES_ENDPOINT or OTEL_EXPORTER_OTLP_ENDPOINT) ' +
      'is set on the hub. These settings adjust it once it is on.',
    settings: [
      {
        key: 'tracing.sweep_seconds',
        title: 'Export interval',
        prose: 'How often the hub sends new traces.',
        kind: seconds(1),
      },
      {
        key: 'tracing.settle_seconds',
        title: 'Waiting time before export',
        prose: 'How long a piece of work must have been finished before its trace is sent. Set 0 to send right away.',
        kind: seconds(0),
      },
      {
        key: 'tracing.batch_limit',
        title: 'Steps per send',
        prose: 'The most finished steps sent at one time.',
        kind: count(1, 'steps'),
      },
      {
        key: 'tracing.max_lag_seconds',
        title: 'Maximum delay',
        prose:
          'How far behind trace export may fall, for example after the hub was offline or during heavy load. ' +
          'Unsent traces older than this are skipped so export can catch up. Skipped traces can be sent later by ' +
          'replaying that period.',
        kind: seconds(1),
      },
      {
        key: 'tracing.replay_max_window',
        title: 'Longest replay period',
        prose:
          'The longest span of time one replay request may cover. The command-line tool splits a longer replay ' +
          'into several requests.',
        kind: seconds(1),
      },
    ],
  },
];

const SPECS = new Map(HUB_SETTING_GROUPS.flatMap((g) => g.settings.map((s) => [s.key, s] as const)));

export function settingSpec(key: string): SettingSpec | undefined {
  return SPECS.get(key);
}

const GROUP_OF = new Map(HUB_SETTING_GROUPS.flatMap((g) => g.settings.map((s) => [s.key, g] as const)));

/** The group a catalogued setting sits under, `undefined` for a key the catalog does not know. */
export function settingGroup(key: string): SettingGroupSpec | undefined {
  return GROUP_OF.get(key);
}

/** A key the catalog does not know yet: shown under "Other", edited as JSON. */
export function fallbackSpec(key: string): SettingSpec {
  return { key, title: key, prose: '', kind: { type: 'json' } };
}
