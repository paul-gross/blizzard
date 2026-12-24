// bzh:frontend-domain-boundary — a minted graph as the hub reads it; no wire, no Angular.

import type { Open } from 'fleet/core';

/** What one choice's `to:` names: a node in this graph, the reserved `done` terminal, another graph, or the
 * reserved `escalate` terminal — which parks the chunk at its node and reaches no node. */
export type ChoiceTargetKind = Open<'node' | 'done' | 'graph' | 'escalate'>;

/** Where a node's step runs. */
export type Executor = Open<'runner' | 'hub'>;

/** Who issues a node's exit judgement. */
export type JudgedBy = Open<'worker' | 'human'>;

export type KnownGraphLifecycle = 'effective' | 'superseded' | 'retired';
/** A graph version's standing within its name's lineage. */
export type GraphLifecycle = Open<KnownGraphLifecycle>;

/** One minted graph version, as the graph list summarizes it. */
export interface GraphSummary {
  readonly graphId: string;
  readonly name: string;
  readonly createdAt: string;
  /** Whether this version is its name's effective one, as the hub judges it. */
  readonly effective: boolean;
  readonly retired: boolean;
  readonly lifecycle: GraphLifecycle;
}

/** One choice a node offers. */
export interface GraphChoice {
  readonly choiceId: string;
  readonly name: string;
  readonly description: string;
}

/** One node of a graph. */
export interface GraphNode {
  readonly nodeId: string;
  readonly name: string;
  /** Whether the node carries a mark, so a box drawn around its name leaves room for one. */
  readonly marked?: boolean;
  readonly executor: Executor;
  readonly mode?: Open<'agent' | 'shell'>;
  /** The session mode, as authored. */
  readonly session: string;
  /** The session a `resume:`/`fresh:` mode names, or `null` for a bare mode. */
  readonly sessionSource: string | null;
  readonly judgedBy: JudgedBy;
  readonly judgementPrompt: string | null;
  readonly action: string | null;
  readonly actionArgs: Readonly<Record<string, readonly string[]>>;
  readonly prompt: string | null;
  readonly checks: readonly string[];
  /** The names of the artifacts the node produces. */
  readonly produces: readonly string[];
  readonly retriesMax: number | null;
  readonly retriesExhausted: string | null;
  readonly choices: readonly GraphChoice[];
}

/** One edge of a graph: a node's choice and where it leads. */
export interface GraphEdge {
  readonly choiceId: string;
  readonly fromNodeId: string;
  readonly toNodeName: string;
  readonly targetKind: ChoiceTargetKind;
  readonly targetGraph: string | null;
  readonly promptAddendum: string | null;
}

/** A session declaration's rotation bounds. */
export interface GraphRotatePolicy {
  readonly maxContextTokens: number | null;
  readonly maxInvocations: number | null;
  readonly maxTranscriptBytes: number | null;
}

/** One graph-level session declaration. */
export interface GraphSession {
  readonly name: string;
  readonly model: readonly string[];
  readonly harnesses: readonly string[];
  readonly effort: string | null;
  readonly compactionWindow: string | null;
  readonly rotate: GraphRotatePolicy | null;
}

/** One minted graph's full immutable structure. */
export interface Graph {
  readonly graphId: string;
  readonly name: string;
  readonly entryNodeId: string;
  readonly retired: boolean;
  readonly nodes: readonly GraphNode[];
  readonly edges: readonly GraphEdge[];
  readonly sessions: readonly GraphSession[];
}
