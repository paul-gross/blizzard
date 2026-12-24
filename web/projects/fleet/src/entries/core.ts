/* The `fleet/core` entry point: the light core concerns. */

export { APP_SCOPE, AppLink, AppScope, type AppScopePolicy, type InAppLink } from '../lib/core/app-scope';
export { laneCountInput, laneStatus } from '../lib/core/chunk-lanes.translate';
export {
  chunkLane as domainChunkLane,
  laneCounts as domainLaneCounts,
  STATUS_LANE as domainStatusLane,
  STATUS_TONE as domainStatusTone,
  unknownLane as domainUnknownLane,
  DONE_LANE,
  columnCount,
  type Lane,
  HUMAN_COLUMN,
  LANE_COLUMNS,
  type LaneCounts,
  LANES,
  type LaneStatus,
  laneTone,
  UNKNOWN_LANE,
} from '../lib/core/chunk-lanes';
export { createCopyFlash } from '../lib/core/clipboard/copy-flash';
export { CommandHints } from '../lib/core/command-hint/command-hints';
export type { CommandHint } from '../lib/core/command-hint/command-hint.domain';
export { shortCommitHash } from '../lib/core/commit-hash';
export { compactRef } from '../lib/core/compact-ref';
export { formatCost, hasCostFigure } from '../lib/core/cost-format';
export type { DaemonTarget } from '../lib/core/daemon-target/daemon-target';
export { errorMessage, problemType } from '../lib/core/error-message';
export { flagGuard } from '../lib/core/flags/flag-guard';
export { type FlagsRead, FlagStore, provideFlags } from '../lib/core/flags/flag-store';
export { readRefusal } from '../lib/core/forms/refusal.translate';
export { readSeconds } from '../lib/core/forms/seconds.domain';
export { readWholeNumber } from '../lib/core/forms/whole-number.domain';
export { harnessName } from '../lib/core/harness-name';
export type {
  HostConnection,
  HostFact,
  HostUsage,
  RunnerSubscription,
  SubscriptionUsage,
} from '../lib/core/host.domain';
export { hostConnection, renewalFailure, renewalResult, sampleMiss } from '../lib/core/host.translate';
export { FLEET_MARKS, type FleetMarks, type MarkOwner, NO_FLEET_MARKS } from '../lib/core/marks/fleet-marks';
export { MarkedName } from '../lib/core/marks/marked-name';
export { MarkedNames } from '../lib/core/marks/marked-names';
export { MarkedRunner } from '../lib/core/marks/marked-runner';
export { type NamePart, namePart, namePartsText } from '../lib/core/marks/name-part';
export { injectPendingMutationVariables, isPendingFor } from '../lib/core/mutation-pending/pending-state';
export { FLEET_CLOCK, injectNowSignal } from '../lib/core/now-signal/now-signal';
export { openLookup, unlisted } from '../lib/core/open-lookup';
export { type Open, openUnknown, openWord, type Unknown } from '../lib/core/open-vocabulary.domain';
export { LIVE_COVERED_POLL_BACKSTOP_MS, RUNNER_LIVE_COVERED_POLL_BACKSTOP_MS } from '../lib/core/polling/polling';
export { chunkDetailKey, chunkTranscriptSegmentKey, chunkTranscriptsKey, chunkWorkItemsKey } from '../lib/core/query-keys';
export { asyncState, asyncStateOf, type AsyncStateQuery, restingAsyncState } from '../lib/core/query-state/query-state';
export { injectRunnerHostNames, RUNNER_HOST_NAMES, RUNNER_NAMES, runnerBoardLabel, runnerBoardNameParts, runnerBoardParts, type RunnerBoardParts, runnerDisplayName, runnerDisplayParts, runnerTitle } from '../lib/core/runner-display-name';
export { SessionEfficiency } from '../lib/core/session-efficiency-view';
export type { SessionEfficiencyInput } from '../lib/core/session-efficiency';
export { parseSettingText, settingValueText } from '../lib/core/setting-value.domain';
export type { Urgency, UrgencyReference } from '../lib/core/urgency/urgency.domain';
export { FleetWhen } from '../lib/core/when-display/fleet-when';
export { ageMs, formatAbsolute, formatAge, formatClockTime, formatHeldFor, formatLocalClockWithDay, formatSeenAgo, formatSeenTag, formatWhen, formatWhenParts, localDay, localDayStart, type LocalClockWithDay } from '../lib/core/when';
export { zoneOptions } from '../lib/core/zones/zones';
