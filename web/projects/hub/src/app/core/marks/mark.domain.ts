// bzh:frontend-domain-boundary — a mark as the hub holds it; no wire, no Angular.

/** A mark: an emoji, or an image named by its digest. Exactly one is set. */
export interface Mark {
  readonly emoji: string | null;
  readonly iconDigest: string | null;
}

/** Something marked, by its id. */
export interface MarkedOwner {
  readonly id: string;
  readonly mark: Mark;
}

/** A marked host, and the runners it lists. */
export interface MarkedHost extends MarkedOwner {
  readonly runnerIds: readonly string[];
}

/** The marked graphs and nodes, superseded and retired mints among them. */
export interface GraphMarks {
  readonly done: readonly MarkedOwner[];
  readonly stopped: readonly MarkedOwner[];
  readonly graphs: readonly MarkedOwner[];
  readonly nodes: readonly MarkedOwner[];
}
