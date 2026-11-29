/* The `fleet/sse` entry point: the live-update transport and its event vocabulary. */

export {
  type BrowserConnection,
  browserConnection,
  browserConnectionLabel,
  primaryReadState,
  streamRefused,
} from '../lib/sse/browser-connection.domain';
export {
  type ActivityFact,
  HubChunkCauseKind,
  type HubChunkCause,
  type HubEventData,
  HubEventKind,
  HubRunnerKind,
  type HubRunnerChangeKind,
  type HubEventType,
  hubEventTypeName,
} from '../lib/sse/hub-events.domain';
export { HUB_EVENT_TYPES, translateCauseAndKind, translateChunkCause, translateHubEvent, translateRunnerKind } from '../lib/sse/hub-events.translate';
export { HUB_EVENT_STREAM_URL, hubEventStreamUrl } from '../lib/sse/hub-events';
export { INVALIDATION_COALESCE_WINDOW_MS, LiveInvalidationSpine } from '../lib/sse/live-invalidation-spine';
export { RUNNER_EVENT_STREAM_URL } from '../lib/sse/runner-events';
export type { RunnerStreamEvent } from '../lib/sse/runner-stream.domain';
export { RUNNER_EVENT_TYPES, translateRunnerStreamEvent } from '../lib/sse/runner-stream.translate';
export {
  backoffDelay,
  EVENT_SOURCE_FACTORY,
  type EventSourceFactory,
  FetchEventSource,
  type FleetEventSource,
  SseService,
  type SseStatus,
} from '../lib/sse/sse.service';
