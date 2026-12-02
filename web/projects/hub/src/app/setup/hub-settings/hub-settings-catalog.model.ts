// What each hub setting means to an operator: its title, prose, and control. The hub's settings read carries each
// key's value and default but not how to edit it, so the control is declared here beside the prose that explains it.

/** A unit a number may be typed in, and how many of the key's base unit one of it holds. */
export interface SettingUnit {
  readonly label: string;
  readonly factor: number;
}

export interface SettingChoice {
  readonly value: string;
  readonly label: string;
  readonly description: string;
}

export type SettingKind =
  | { readonly type: 'bool'; readonly on: string; readonly off: string }
  | { readonly type: 'enum'; readonly choices: readonly SettingChoice[] }
  | {
      readonly type: 'number';
      readonly integer: boolean;
      readonly min: number;
      /** Inclusive when set. */
      readonly max?: number;
      /** The key's base unit, as the raw-value hint names it. */
      readonly base: string;
      /** Units the value may be typed in, smallest first; absent for a plain count. */
      readonly units?: readonly SettingUnit[];
    }
  | { readonly type: 'set'; readonly choices: readonly SettingChoice[] }
  | { readonly type: 'json' };

export interface SettingSpec {
  readonly key: string;
  readonly title: string;
  readonly prose: string;
  readonly kind: SettingKind;
}

export interface SettingGroupSpec {
  readonly id: string;
  readonly title: string;
  readonly intro: string;
  readonly settings: readonly SettingSpec[];
}

const KIB = 1024;
const MIB = KIB * KIB;
const GIB = MIB * KIB;
export const SECOND_UNITS: readonly SettingUnit[] = [
  { label: 'seconds', factor: 1 },
  { label: 'minutes', factor: 60 },
  { label: 'hours', factor: 3600 },
  { label: 'days', factor: 86400 },
];
export const BYTE_UNITS: readonly SettingUnit[] = [
  { label: 'KiB', factor: KIB },
  { label: 'MiB', factor: MIB },
  { label: 'GiB', factor: GIB },
];

const seconds = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'seconds', units: SECOND_UNITS });
const bytes = (min: number): SettingKind => ({ type: 'number', integer: true, min, base: 'bytes', units: BYTE_UNITS });
const count = (min: number, base: string): SettingKind => ({ type: 'number', integer: true, min, base });

const WARN_ENFORCE = (subject: string): SettingKind => ({
  type: 'enum',
  choices: [
    { value: 'warn', label: 'Warn', description: `A failed ${subject} is logged on the hub and the submission proceeds.` },
    { value: 'enforce', label: 'Enforce', description: `A failed ${subject} rejects the submission.` },
  ],
});

/** Every settable hub key, grouped by what an operator is doing when they reach for it. */
export const HUB_SETTING_GROUPS: readonly SettingGroupSpec[] = [
  {
    id: 'work-checks',
    title: 'Work submission checks',
    intro:
      'Two independent checks the hub runs when a runner submits work for a chunk. Each starts in warn mode so a ' +
      'fleet can watch the hub log for failures before turning rejection on.',
    settings: [
      {
        key: 'route_token_mode',
        title: 'Route token check',
        prose:
          "Whether a chunk-scoped write must present the token of the chunk's live route, from the runner that holds " +
          'it. Under warn, a missing or mismatched token is only logged; under enforce, it is rejected before the ' +
          'write lands.',
        kind: WARN_ENFORCE('route token check'),
      },
      {
        key: 'produces_mode',
        title: 'Declared outputs check',
        prose:
          "Whether a submission must cover every name its node declares under produces — with an explicit " +
          '`blizzard runner attach` or a covering git commit. Under enforce, a submission missing one is rejected ' +
          'and the missing names are reported back.',
        kind: WARN_ENFORCE('declared-outputs check'),
      },
    ],
  },
  {
    id: 'forge',
    title: 'Forge integration',
    intro: 'How the hub talks to the forges behind your work sources — reading status back, and closing items.',
    settings: [
      {
        key: 'annotation_interval_seconds',
        title: 'Forge status sweep interval',
        prose:
          'How often the forge-status sweep runs. It is consulted only when a work source annotates. Shorter ' +
          'intervals surface forge changes sooner at the cost of more forge API calls.',
        kind: seconds(1),
      },
      {
        key: 'close_forge_writes_enabled',
        title: 'Close items on the forge',
        prose:
          "Whether closing work may write to a configured source's forge. Turn this off on any hub that is not the " +
          "canonical one — a staging or snapshot hub — so it cannot close real items. The built-in hub source never " +
          'writes to a forge and is unaffected.',
        kind: { type: 'bool', on: 'Forge writes allowed', off: 'Forge writes declined' },
      },
    ],
  },
  {
    id: 'actions',
    title: 'Hub actions',
    intro: 'Bounds on the work the hub itself performs.',
    settings: [
      {
        key: 'action_pass_seconds',
        title: 'Action pass time limit',
        prose:
          'The longest one hub action pass may run. A pass that overruns is cancelled at its next await, and the ' +
          'hub waits a further 30 seconds of grace before letting it go. An effect already being written always ' +
          'finishes first, so the limit never splits a durable write.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'sign-in',
    title: 'Sign-in protection',
    intro:
      'A per-client-address rate limit on the provider sign-in routes. Each address gets a bucket of attempts that ' +
      'refills steadily; the buckets live in memory, so a hub restart resets them.',
    settings: [
      {
        key: 'auth.login_throttle.enabled',
        title: 'Throttle sign-in attempts',
        prose: 'Whether sign-in attempts are rate limited per client address at all.',
        kind: { type: 'bool', on: 'Throttling on', off: 'Throttling off' },
      },
      {
        key: 'auth.login_throttle.capacity',
        title: 'Attempts before throttling',
        prose:
          'How many sign-in attempts one address may make in a burst before it is throttled — the size of its ' +
          'bucket. Raise it if many people sign in from behind one shared address.',
        kind: count(1, 'attempts'),
      },
      {
        key: 'auth.login_throttle.refill_seconds',
        title: 'Seconds per regained attempt',
        prose:
          'How long an address waits to earn back one attempt; the bucket refills continuously at this rate, ' +
          'up to the attempts it may make at once.',
        kind: { type: 'number', integer: false, min: Number.MIN_VALUE, base: 'seconds' },
      },
    ],
  },
  {
    id: 'transcripts',
    title: 'Transcript storage limits',
    intro:
      'Ceilings on the agent conversation transcripts runners ship to the hub. A record that would cross one is ' +
      'rejected rather than stored, so these bound how much disk transcripts can take.',
    settings: [
      {
        key: 'transcripts.record_max_bytes',
        title: 'Largest single record',
        prose:
          'The most raw turn bytes one shipped record may carry. A backstop against a misbehaving runner rather ' +
          'than a working limit: a record over it is lost whole.',
        kind: bytes(1),
      },
      {
        key: 'transcripts.chunk_budget_max_bytes',
        title: 'Budget per chunk',
        prose:
          "The most transcript bytes stored for one chunk across all its sessions. Once a chunk's stored bytes " +
          'would pass it, further records for that chunk are rejected.',
        kind: bytes(1),
      },
      {
        key: 'transcripts.runner_daily_rate_max_bytes',
        title: 'Daily budget per runner',
        prose:
          'The most transcript bytes one runner may ship in any rolling 24 hours. Records past it are rejected until ' +
          'the window rolls forward.',
        kind: bytes(1),
      },
    ],
  },
  {
    id: 'egress',
    title: 'Analytics export',
    intro:
      'Fact egress writes closed steps, usage, and transcript events as immutable files an analytics tool can load. ' +
      "It runs only when `egress.directory` is set in the hub's config file; these settings tune it once it does.",
    settings: [
      {
        key: 'egress.datasets',
        title: 'Exported datasets',
        prose: 'Which datasets each export pass writes. At least one is required.',
        kind: {
          type: 'set',
          choices: [
            { value: 'steps', label: 'Steps', description: 'Closed steps.' },
            { value: 'invocations', label: 'Invocations', description: 'Usage facts.' },
            { value: 'events', label: 'Events', description: 'Events derived from transcripts.' },
          ],
        },
      },
      {
        key: 'egress.extractor_versions',
        title: 'Event extractor versions',
        prose: 'Which extractor versions’ derivations the events dataset writes.',
        kind: {
          type: 'enum',
          choices: [
            { value: 'current', label: 'Current', description: "Only the hub's current extractor version." },
            { value: 'all', label: 'All', description: 'Every extractor version on record.' },
          ],
        },
      },
      {
        key: 'egress.sweep_seconds',
        title: 'Export interval',
        prose: 'How often the export sweep runs.',
        kind: seconds(1),
      },
      {
        key: 'egress.settle_seconds',
        title: 'Settle time',
        prose:
          'How long a closed step or usage fact must have stood before it is exported. 0 exports at once; a delay ' +
          'lets late-arriving facts land first.',
        kind: seconds(0),
      },
      {
        key: 'egress.batch_limit',
        title: 'Rows per read',
        prose: 'The most rows a pass reads from the store at a time.',
        kind: count(1, 'rows'),
      },
      {
        key: 'egress.max_rows_per_file',
        title: 'Rows per file',
        prose: 'The most rows one export file holds; a larger batch is split across files.',
        kind: count(1, 'rows'),
      },
      {
        key: 'egress.min_free_bytes',
        title: 'Minimum free disk space',
        prose:
          'The free space the export directory must keep. A write that would leave less is refused and reported ' +
          'as a failure instead of filling the disk. 0 disables the check.',
        kind: bytes(0),
      },
      {
        key: 'egress.backfill_max_window',
        title: 'Widest backfill window',
        prose: 'The widest time window one backfill may write. A wider request is refused, not split.',
        kind: seconds(1),
      },
    ],
  },
  {
    id: 'tracing',
    title: 'Trace export',
    intro:
      "Fleet traces are exported over OTLP, and only when OpenTelemetry's own endpoint variables " +
      '(OTEL_EXPORTER_OTLP_TRACES_ENDPOINT or OTEL_EXPORTER_OTLP_ENDPOINT) are set on the hub. These settings tune ' +
      'the export sweep once it runs.',
    settings: [
      {
        key: 'tracing.sweep_seconds',
        title: 'Export interval',
        prose: 'How often the trace export sweep runs.',
        kind: seconds(1),
      },
      {
        key: 'tracing.settle_seconds',
        title: 'Settle time',
        prose: 'How long a closed unit must have been closed before it is exported. 0 exports at once.',
        kind: seconds(0),
      },
      {
        key: 'tracing.batch_limit',
        title: 'Steps per export',
        prose: 'The most closed steps sent in one export.',
        kind: count(1, 'steps'),
      },
      {
        key: 'tracing.max_lag_seconds',
        title: 'Maximum lag',
        prose:
          'How far behind the export may fall. Anything unsent and older than this is skipped and the export ' +
          'jumps forward — after the hub was off, or when it cannot keep up. Traces in the gap can be sent later ' +
          'with a replay.',
        kind: seconds(1),
      },
      {
        key: 'tracing.replay_max_window',
        title: 'Widest replay window',
        prose: 'The widest window one replay request may cover. The CLI sends a longer replay as several windows.',
        kind: seconds(1),
      },
    ],
  },
];

const SPECS = new Map(HUB_SETTING_GROUPS.flatMap((g) => g.settings.map((s) => [s.key, s] as const)));

export function settingSpec(key: string): SettingSpec | undefined {
  return SPECS.get(key);
}

/** A key the catalog does not know yet: shown under "Other", edited as JSON. */
export function fallbackSpec(key: string): SettingSpec {
  return { key, title: key, prose: '', kind: { type: 'json' } };
}
