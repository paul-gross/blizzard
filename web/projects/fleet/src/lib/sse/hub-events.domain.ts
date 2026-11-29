/** Hub stream vocabulary, independent of the generated transport types. */
export const HubEventKind = {
  CHUNK_CHANGED: 'chunk-changed', QUESTION_ASKED: 'question-asked', QUESTION_ANSWERED: 'question-answered',
  DECISION_OPENED: 'decision-opened', DECISION_RESOLVED: 'decision-resolved', QUEUE_CHANGED: 'queue-changed',
  RUNNER_CHANGED: 'runner-changed', HOST_CHANGED: 'host-changed', FLOW_CHANGED: 'flow-changed', EVENT_LOGGED: 'event-logged',
} as const;
export type HubEventKind = typeof HubEventKind[keyof typeof HubEventKind];

/** Known event kinds are distinct from an unforeseen wire name. */
export type HubEventType = HubEventKind | { readonly kind: 'unknown'; readonly raw: string };

export function hubEventTypeName(type: HubEventType): string {
  return typeof type === 'string' ? type : type.raw;
}

/** The causes a chunk change is reported under: the whole live vocabulary, wider than the Activity feed's. */
export const HubChunkCauseKind = {
  MINTED: 'minted',
  PROMOTED: 'promoted',
  DEMOTED: 'demoted',
  GROUPED: 'grouped',
  CLAIMED: 'claimed',
  NODE_COMPLETED: 'node-completed',
  MIGRATED: 'migrated',
  DECISION_SUBMITTED: 'decision-submitted',
  DECISION_RESOLVED: 'decision-resolved',
  QUESTION_ASKED: 'question-asked',
  QUESTION_ANSWERED: 'question-answered',
  ESCALATED: 'escalated',
  REQUEUED: 'requeued',
  RESTARTED: 'restarted',
  DETACHED: 'detached',
  RELEASED: 'released',
  PAUSED: 'paused',
  RESUMED: 'resumed',
  STOPPED: 'stopped',
  COMPLETED: 'completed',
  HUB_ADVANCED: 'hub-advanced',
  DELETED: 'deleted',
  EDITED: 'edited',
} as const;
export type HubChunkCauseKind = typeof HubChunkCauseKind[keyof typeof HubChunkCauseKind];

/** A known cause, or an unforeseen one carrying its raw value. */
export type HubChunkCause = HubChunkCauseKind | { readonly kind: 'unknown'; readonly raw: string };

/** The kinds a runner change is reported under: the whole live vocabulary, wider than the Activity feed's. */
export const HubRunnerKind = {
  PAUSED: 'paused',
  RESUMED: 'resumed',
  LOCALLY_PAUSED: 'locally-paused',
  LOCALLY_RESUMED: 'locally-resumed',
  ADDED: 'added',
  REGISTERED: 'registered',
  HEARTBEAT: 'heartbeat',
  EXTERNAL_USAGE: 'external-usage',
  RETIRED: 'retired',
  REINSTATED: 'reinstated',
  TOKEN_REVOKED: 'token-revoked',
} as const;
export type HubRunnerKind = typeof HubRunnerKind[keyof typeof HubRunnerKind];

/** A known runner change kind, or an unforeseen one carrying its raw value. */
export type HubRunnerChange = HubRunnerKind | { readonly kind: 'unknown'; readonly raw: string };

/** Facts used by live invalidation and Activity. */
export interface HubEventData {
  /** Original payload of an unfamiliar frame, retained for diagnostics. */
  readonly raw?: unknown;
  readonly key?: string | null;
  readonly chunk_id?: string | null;
  readonly runner_id?: string | null;
  readonly runner_name?: string | null;
  readonly host_id?: string | null;
  readonly host_name?: string | null;
  readonly question_id?: string | null;
  readonly decision_id?: string | null;
  readonly flow_id?: string | null;
  readonly submission_id?: string | null;
  readonly project_id?: string | null;
  readonly graph_id?: string | null;
  readonly status?: string | null;
  readonly prev_status?: string | null;
  readonly node?: string | null;
  readonly prev_node?: string | null;
  readonly transition_from?: string | null;
  readonly transition_to?: string | null;
  readonly cause?: HubChunkCause | null;
  /** A runner-changed fact's kind. */
  readonly runner_kind?: HubRunnerChange | null;
  /** The open `kind` of other facts; never set on a runner-changed one. */
  readonly kind?: string | null;
  readonly by?: string | null;
  readonly reason?: string | null;
  readonly severity?: string | null;
  readonly outcome?: string | null;
  readonly terminal?: boolean;
}

/** A durable activity row and a live frame share this payload contract. */
export interface ActivityFact {
  readonly type: HubEventType;
  readonly data: HubEventData;
  readonly key?: string;
  readonly at: number;
}
