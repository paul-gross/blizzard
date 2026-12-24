/*
 * Eager-shell entry point of the `fleet` shared library (`fleet/shell`):
 * named re-exports of exactly what an app's eager shell statically reaches
 * (`bzh:frontend-eager-shell-entry`, gated by `web:bundle-composition`).
 */

export { AppShell } from './lib/shell/app-shell/app-shell';
export { BoardHeader } from './lib/shell/board-header/board-header';
export { EVENT_SOURCE_FACTORY, FetchEventSource, SseService, type EventSourceFactory, type SseStatus } from './lib/sse/sse.service';
export {
  type BrowserConnection,
  browserConnection,
  browserConnectionLabel,
  primaryReadState,
} from './lib/sse/browser-connection.domain';
export { INVALIDATION_COALESCE_WINDOW_MS, LiveInvalidationSpine } from './lib/sse/live-invalidation-spine';
export { HUB_EVENT_TYPES, hubEventStreamUrl } from './lib/sse/hub-events';
export {
  HubChunkCauseKind, HubEventKind,
  type ActivityFact, type HubChunkCause, type HubEventData, type HubEventType, type HubRunnerChangeKind,
} from './lib/sse/hub-events.domain';
export { translateChunkCause, translateHubEvent, translateRunnerKind } from './lib/sse/hub-events.translate';
export { ActivityChunkChangeCause, ActivityRunnerChangeKind } from './lib/api/hub/types.gen';
export { openLookup } from './lib/core/open-lookup';
export { openUnknown } from './lib/core/open-vocabulary.domain';
export { chunkDetailKey, chunkWorkItemsKey } from './lib/core/query-keys';
export { FLEET_CLOCK, injectNowSignal } from './lib/core/now-signal/now-signal';
export { RUNNER_HOST_NAMES, RUNNER_NAMES } from './lib/core/runner-display-name';
export { FLEET_MARKS, type FleetMarks } from './lib/core/marks/fleet-marks';
export type { KitMarkValue } from './lib/kit/kit-mark';
export { FlagStore, provideFlags, type FlagsRead } from './lib/core/flags/flag-store';
export { flagGuard } from './lib/core/flags/flag-guard';
export { APP_SCOPE, AppLink, AppScope, type AppScopePolicy, type InAppLink } from './lib/core/app-scope';

export { ViewportService } from './lib/core/viewport/viewport-service';
export { matchesMobileViewport } from './lib/core/viewport/matches-mobile-viewport';
export { provideViewportRenavigation } from './lib/core/viewport/viewport-renavigation';

export { KitTab, KitTabStrip } from './lib/kit/kit-tab';
export { KitChip } from './lib/kit/kit-chips';
export { KitSwatch } from './lib/kit/kit-swatch';
export { MobileTabBar, type MobileTabItem } from './lib/shell/mobile-chrome/mobile-tab-bar';
export { MobileAppbar } from './lib/shell/mobile-chrome/mobile-appbar';
export { KitSkeleton } from './lib/kit/kit-skeleton';

export { KitButton } from './lib/kit/kit-button';
export { KitErrorLine } from './lib/kit/kit-error-line';
export { errorMessage, problemType } from './lib/core/error-message';
export { LIVE_COVERED_POLL_BACKSTOP_MS } from './lib/core/polling/polling';
export { client as hubClient } from './lib/api/hub/client.gen';
export {
  chunkCountsApiChunkCountsGet,
  fleetSpendApiSpendGet,
  flagsApiFlagsGet,
  getProjectApiProjectsProjectGet,
  getMarkIconApiMarksIconsDigestGet,
  healthApiHealthGet,
  listGraphMarksApiMarksGraphsGet,
  listHostsApiHostsGet,
  listChunksApiChunksGet,
  listDecisionsApiDecisionsGet,
  listOpenQuestionsApiQuestionsGet,
  listProjectsApiProjectsGet,
  listProvidersApiAuthProvidersGet,
  listRunnersApiRunnersGet,
  logoutApiAuthLogoutPost,
  meApiMeGet,
} from './lib/api/hub/sdk.gen';
export type {
  ChunkCountsView,
  ChunkSummary,
  ChunksPageView,
  DecisionView,
  FlagsResponse,
  FleetSpendView,
  GraphMarksView,
  HostRegistryView,
  MarkView,
  MeResponse,
  MeTenant,
  ProjectNotFoundProblem,
  ProjectView,
  ProviderSummary,
  QuestionView,
  RunnerRegistryView,
} from './lib/api/hub/types.gen';
export { KitChipGroup } from './lib/kit/kit-chip-group';
export { KitChipOptionDirective } from './lib/kit/kit-chip-option';

export { laneCountInput, laneStatus } from './lib/core/chunk-lanes.translate';
export type { LaneCounts, LaneStatus } from './lib/core/chunk-lanes';

export type { HostFact, HostUsage, SubscriptionUsage } from './lib/core/host.domain';
export { hostConnection, sampleMiss } from './lib/core/host.translate';
export type { SubscriptionUsageView, HostSubscriptionUsageView } from './lib/api/hub';
