import { bounceReason, compactBounce, parseBounceEnvelope, type ParsedBounceEnvelope } from 'fleet/chunk-detail';
import { type ChunkDetailAggregate } from 'fleet/chunk-page';
import { formatAbsolute, formatSeenTag, formatWhen, formatWhenParts, openWord, shortCommitHash, type Unknown } from 'fleet/core';
import { type Tone } from 'fleet/kit';

import { ordinal, placeInLine, placeStateLabel, placeStateTone } from '../core/flow-place.model';
import type { DeliveryFlow, DeliveryFlowFact, DeliveryRepository, DeliveryTransition } from './delivery.domain';
import { deliveryDiagnostic, deliveryFailureLabel } from './delivery-failure-label.model';

type ChunkDetail = Pick<ChunkDetailAggregate,
  'artifacts' | 'awaiting_external_merge' | 'bounces' | 'closed_prs' | 'flow_places' | 'flow_record' | 'history' | 'landed_repos' | 'open_prs'>;
type FlowFactView = DeliveryFlowFact;
type BounceUnlandedRepo = ParsedBounceEnvelope['unlanded'][number];

/** A link the drawer draws. */
export interface DrawerLink {
  readonly text: string;
  readonly url: string | null;
}

/** One repository the chunk delivers to, as the drawer's repo block draws it. */
export interface DrawerRepo {
  /** `blizzard`. */
  readonly name: string;
  readonly forge: string;
  readonly state: string;
  readonly tone: Tone;
  readonly prs: readonly DrawerLink[];
  readonly branch: string | null;
  readonly commit: DrawerLink | null;
  /** The last settled attempt on the repo's flow: its outcome and age, or `null` for none. */
  readonly lastAttempt: { readonly outcome: string; readonly tone: Tone; readonly age: string; readonly title: string } | null;
}

/** One entry of the delivery history. */
export interface HistoryEntry {
  readonly bounce?: ReturnType<typeof compactBounce>;
  readonly id: string;
  readonly at: string;
  /** The short stamp — `13:25`, `Yesterday 23:52`, a date. */
  readonly when: string;
  /** The instant split for a two-line stamp: the day (empty today) over the `HH:MM`. */
  readonly whenParts: { readonly day: string; readonly time: string };
  readonly whenTitle: string;
  readonly age: string;
  /** The repositories it happened on, each once; empty for a chunk-wide entry. */
  readonly repos: readonly string[];
  readonly text: string;
  /** The short hash of the commit a landing wrote, read after `text`; `null` for any other entry. */
  readonly commit: string | null;
  readonly rawOutcome: string | null;
  /** {@link HistoryTone}: `null` reads in the default text colour. */
  readonly tone: HistoryTone;
  /** A bounce's full account. */
  readonly detail: string | null;
  /** The key of the bounce's log artifact, or `null`. */
  readonly logKey: string | null;
  /** Whether this is a graph transition stitched in beside a delivery event, drawn secondary to the events. */
  readonly transition: boolean;
  /** A transition's parts — the node it left, the choice that moved it, the node it reached; `null` for an event. */
  readonly move: { readonly graph: string | null; readonly from: string; readonly choice: string | null; readonly to: string } | null;
}

export interface DrawerSummary {
  readonly attempts: number;
  readonly bounces: number;
  /** From the first submission to the landing, or to now: `[1h 53m]`; `null` before any submission. */
  readonly span: string | null;
  readonly spanLanded: boolean;
  readonly reposLanded: number;
  readonly reposTotal: number;
}

export interface DeliveryDrawerView {
  readonly repos: readonly DrawerRepo[];
  readonly history: readonly HistoryEntry[];
  readonly summary: DrawerSummary;
}

/** Whether a settled turn's submission was withdrawn right after it: the flow's next fact in record order (by `id`,
 * never by instant) is a withdrawal of the same submission. `facts` is one flow's facts in any order. */
export function withdrawnAfter(facts: readonly FlowFactView[], turn: FlowFactView): boolean {
  const next = facts.filter((fact) => fact.id > turn.id).sort((a, b) => a.id - b.id)[0];
  return next?.kind === 'withdrawn' && next.submission_id === turn.submission_id;
}

/** The repositories a bounce left unlanded, by forge-side `owner/repo` — none for an envelope that does not parse. */
function unlandedOf(envelope: Pick<ParsedBounceEnvelope, 'unlanded'> | null): readonly BounceUnlandedRepo[] {
  return envelope?.unlanded ?? [];
}

function shortName(forge: string): string {
  return forge.split('/').pop() ?? forge;
}

/** Each flow's forge-side `owner/repo`, by flow id. */
function flowForges(flows: readonly DeliveryFlow[], repositories: readonly DeliveryRepository[]): ReadonlyMap<string, string> {
  return new Map(
    flows.flatMap((flow) => {
      const repository = repositories.find((each) => each.repository_id === flow.repository_id);
      return repository ? [[flow.flow_id, `${repository.owner}/${repository.repo}`] as const] : [];
    }),
  );
}

function stamp(at: string, now: number): Pick<HistoryEntry, 'at' | 'when' | 'whenParts' | 'whenTitle' | 'age'> {
  return { at, when: formatWhen(at, new Date(now)), whenParts: formatWhenParts(at, new Date(now)), whenTitle: formatAbsolute(at), age: formatSeenTag(at, now) };
}

/** A history entry's colour, by meaning alone: success green (`done`), routine rework amber (`waiting`), a problem red
 * (`needs`), passive waiting and context grey (`idle`), and neutral progress the default text colour (`null`). */
export type HistoryTone = 'done' | 'waiting' | 'needs' | 'idle' | null;

/** The tone of a delivery event: a landing succeeds; a turn or bounce the hub marks as routine rework waits on the step
 * that takes it up; any other turn that settled without landing — sent back, or ended judging nothing — any other
 * bounce, and a withdrawal are problems; a run of waits and a transition are context; anything else is neutral
 * progress. */
function historyTone(kind: Exclude<DeliveryFlowFact['kind'], Unknown> | 'unknown' | 'bounced' | 'polls' | 'transition', rework = false): HistoryTone {
  switch (kind) {
    case 'landed':
      return 'done';
    case 'bounced':
    case 'turn-ended':
      return rework ? 'waiting' : 'needs';
    case 'withdrawn':
      return 'needs';
    case 'polls':
    case 'transition':
      return 'idle';
    default:
      return null;
  }
}

/** A settled turn's tone: a landing done, routine rework waiting on the step that takes it up, any other verdict
 * stale. */
function verdictTone(turn: FlowFactView): Tone {
  if (turn.verdict === 'landed') return 'done';
  return turn.rework ? 'waiting' : 'stale';
}

/** `HH:MM` of an instant. */
function clock(at: string): string {
  return formatWhenParts(at, new Date(at)).time;
}

function draft(id: string, at: string, now: number, repo: string | null, text: string, tone: HistoryTone): HistoryEntry {
  return { id, ...stamp(at, now), repos: repo ? [repo] : [], text, commit: null, rawOutcome: null, tone, detail: null, logKey: null, transition: false, move: null };
}

/**
 * One flow's facts as history entries, oldest first. A run of waits — a turn started and ended only waiting, again and
 * again — folds into one `waiting on checks` entry; any other turn that settles reads as its outcome, the turn's start
 * folded in. A turn whose submission landed on the flow folds into that landed entry, whatever its verdict — one fenced
 * off its routing after the merge included; a landing that judged its submission with nothing to merge, so no landed
 * fact, reads as its own `landed · no changes`. A withdrawal right after the turn entry it caused joins that entry,
 * and one right after a landing is the landing's own.
 */
function flowEntries(facts: readonly FlowFactView[], repo: string | null, now: number): HistoryEntry[] {
  const out: HistoryEntry[] = [];
  let polls: FlowFactView[] = [];
  const flushPolls = (): void => {
    const first = polls[0];
    const last = polls[polls.length - 1];
    if (first && last) {
      const count = polls.filter((fact) => fact.kind === 'turn-ended').length;
      const span = clock(first.at) === clock(last.at) ? clock(first.at) : `${clock(first.at)}–${clock(last.at)}`;
      out.push({ ...draft(`poll-${first.id}`, last.at, now, repo, `waiting on checks · ${count} poll${count === 1 ? '' : 's'} · ${span}`, historyTone('polls')) });
    }
    polls = [];
  };
  facts.forEach((fact, index) => {
    if (fact.kind === 'turn-started') {
      // The turn's own end, past a landed fact its pass wrote on the way.
      const end = facts.slice(index + 1).find((each) => each.kind !== 'landed');
      if (end?.kind === 'turn-ended' && !end.wait) return;
      if (end?.kind === 'turn-ended' || polls.length > 0) {
        polls.push(fact);
        return;
      }
      flushPolls();
      out.push(draft(`f-${fact.id}`, fact.at, now, repo, 'landing attempt started', historyTone('turn-started')));
      return;
    }
    if (fact.kind === 'turn-ended' && fact.wait) {
      polls.push(fact);
      return;
    }
    flushPolls();
    if (fact.kind === 'submitted') out.push(draft(`f-${fact.id}`, fact.at, now, repo, 'queued', historyTone('submitted')));
    else if (fact.kind === 'landed') out.push({ ...draft(`f-${fact.id}`, fact.at, now, repo, 'landed', historyTone('landed')), commit: fact.revision ? shortCommitHash(fact.revision) : null });
    else if (fact.kind === 'turn-ended' && facts.some((each) => each.kind === 'landed' && each.submission_id === fact.submission_id)) return;
    else if (fact.kind === 'turn-ended' && fact.verdict === 'landed') {
      // A landing with nothing to merge writes no `landed` fact; its turn speaks for it.
      out.push(draft(`f-${fact.id}`, fact.at, now, repo, 'landed · no changes', historyTone('landed')));
    } else if (fact.kind === 'turn-ended') {
      const withdrawn = withdrawnAfter(facts, fact);
      const rawOutcome = fact.outcome === null ? null : openWord(fact.outcome);
      const outcome = fact.verdict === 'bounced' ? deliveryFailureLabel(fact.outcome) : rawOutcome;
      out.push({ ...draft(`f-${fact.id}`, fact.at, now, repo, `landing attempt ${outcome}${withdrawn ? ' · withdrawn' : ''}`, historyTone('turn-ended', fact.rework)), rawOutcome });
    } else if (fact.kind === 'withdrawn') {
      const prev = facts[index - 1];
      if (prev?.submission_id === fact.submission_id && (prev.kind === 'landed' || (prev.kind === 'turn-ended' && !prev.wait))) return;
      out.push(draft(`f-${fact.id}`, fact.at, now, repo, `withdrawn${fact.outcome ? ` (${openWord(fact.outcome)})` : ''}`, historyTone('withdrawn')));
    } else out.push(draft(`f-${fact.id}`, fact.at, now, repo, openWord(fact.kind), null));
  });
  flushPolls();
  return out;
}

/** Entries the same thing said on several flows at the same moment — a two-repo chunk's submission, its shared
 * turn's outcome — merge into one, naming every repository. */
function mergeAcrossFlows(drafts: readonly HistoryEntry[]): HistoryEntry[] {
  const merged = new Map<string, HistoryEntry>();
  for (const entry of drafts) {
    const key = JSON.stringify([entry.text.replace(/ · \d+ polls?.*$/, ''), entry.at.slice(0, 19), entry.commit, entry.rawOutcome]);
    const held = merged.get(key);
    merged.set(key, held ? { ...held, repos: [...held.repos, ...entry.repos] } : entry);
  }
  return [...merged.values()];
}

/** The log artifact a bounce names: the newest artifact of that name recorded no later than the bounce. */
function logKey(detail: ChunkDetail, name: string | null, at: string): string | null {
  if (name === null) return null;
  const candidates = detail.artifacts.filter((artifact) => artifact.name === name && (artifact.recorded_at ?? '') <= at).sort((a, b) => (b.recorded_at ?? '').localeCompare(a.recorded_at ?? ''));
  return candidates[0]?.key ?? null;
}

function bounceEntry(detail: ChunkDetail, bounce: ChunkDetail['bounces'][number], index: number, now: number): HistoryEntry {
  const envelope = parseBounceEnvelope(bounce.envelope);
  const cause = openWord(bounce.cause);
  const compact = compactBounce(bounce.envelope, cause);
  return {
    ...draft(`b-${index}`, bounce.recorded_at, now, null, `bounced · ${deliveryFailureLabel(bounce.cause)}`, historyTone('bounced', bounce.rework)),
    bounce: { ...compact, full: deliveryDiagnostic(compact.full, cause) },
    repos: unlandedOf(envelope).map((each) => shortName(each.repo)),
    detail: envelope?.diagnostic ? envelope.diagnostic : envelope?.diagnostic === undefined && envelope?.detail ? bounceReason(bounce.envelope) : null,
    logKey: logKey(detail, envelope?.action?.log_artifact ?? null, bounce.recorded_at),
  };
}

function transitionText(transition: DeliveryTransition): string {
  const choice = transition.choice_name ? ` · ${transition.choice_name}` : '';
  return `${transition.from_node_name ?? 'start'}${choice} → ${transition.to_node_name ?? 'end'}`;
}

/**
 * The graph transitions that frame the delivery events: for each anchor instant, the latest transition at or before it
 * and the earliest after it, each once — the chunk's route into and out of every delivery event, whatever its graph
 * names its nodes. `transitions` must be sorted by `recorded_at`.
 */
function framingTransitions(transitions: readonly DeliveryTransition[], anchors: readonly string[]): readonly DeliveryTransition[] {
  const picked = new Set<number>();
  for (const at of anchors) {
    const after = transitions.findIndex((transition) => transition.recorded_at > at);
    const before = (after === -1 ? transitions.length : after) - 1;
    if (before >= 0) picked.add(before);
    if (after !== -1) picked.add(after);
  }
  return [...picked].sort((a, b) => a - b).map((index) => transitions[index]);
}

/** The chunk's delivery history, newest first: its facts on every flow, its bounces, and the graph transitions
 * immediately before and after each of them. */
export function deliveryHistory(detail: ChunkDetail, forges: ReadonlyMap<string, string>, now: number): readonly HistoryEntry[] {
  const byFlow = new Map<string, FlowFactView[]>();
  for (const fact of [...detail.flow_record].sort((a, b) => a.at.localeCompare(b.at) || a.id - b.id)) {
    byFlow.set(fact.flow_id, [...(byFlow.get(fact.flow_id) ?? []), fact]);
  }
  const flowDrafts = mergeAcrossFlows(
    [...byFlow.entries()].flatMap(([flowId, facts]) => {
      const forge = forges.get(flowId);
      return flowEntries(facts, forge ? shortName(forge) : null, now);
    }),
  );
  const bounces = detail.bounces.map((bounce, index) => bounceEntry(detail, bounce, index, now));
  const sorted = [...detail.history].sort((a, b) => a.recorded_at.localeCompare(b.recorded_at));
  const transitions = framingTransitions(sorted, [...flowDrafts, ...bounces].map((entry) => entry.at)).map((transition, index) => ({
    ...draft(`t-${index}`, transition.recorded_at, now, null, transitionText(transition), historyTone('transition')),
    transition: true,
    move: { graph: transition.graph_name ?? null, from: transition.from_node_name ?? 'start', choice: transition.choice_name ?? null, to: transition.to_node_name ?? 'end' },
  }));
  return [...flowDrafts, ...transitions, ...bounces]
    .sort((a, b) => b.at.localeCompare(a.at))
    .map((entry) => ({ ...entry, repos: [...new Set(entry.repos)] }));
}

/** Every repository the chunk touches, by forge-side `owner/repo`, in first-seen order. */
function chunkForges(detail: ChunkDetail, forges: ReadonlyMap<string, string>): readonly string[] {
  const seen = [
    ...detail.flow_record.flatMap((fact) => forges.get(fact.flow_id) ?? []),
    ...detail.flow_places.flatMap((place) => forges.get(place.flow_id) ?? []),
    ...detail.open_prs.map((pr) => pr.repo),
    ...detail.closed_prs.map((pr) => pr.repo),
    ...detail.landed_repos.map((landed) => landed.repo),
  ];
  return [...new Set(seen)];
}

/** Whether a `no-code/` marker among the chunk's artifacts resolved `forge` as needing no code, for the commit it
 * declares there now when one is known. */
function resolvedNoCode(detail: ChunkDetail, forge: string, committed: { branch_name?: string | null; commit_hash?: string | null } | undefined): boolean {
  return detail.artifacts.some((artifact) => {
    if (!artifact.name.startsWith('no-code/') || !artifact.content) return false;
    let marker: unknown;
    try {
      marker = JSON.parse(artifact.content);
    } catch {
      return false;
    }
    const { repo, branch, commit } = (marker ?? {}) as Record<string, unknown>;
    if (typeof repo !== 'string' || repo.toLowerCase() !== forge.toLowerCase()) return false;
    return !committed || (branch === committed.branch_name && commit === committed.commit_hash);
  });
}

function repoBlock(detail: ChunkDetail, forge: string, forges: ReadonlyMap<string, string>, now: number): DrawerRepo {
  const flowIds = new Set([...forges.entries()].filter(([, each]) => each === forge).map(([flowId]) => flowId));
  const landed = detail.landed_repos.find((each) => each.repo === forge);
  const place = detail.flow_places.find((each) => flowIds.has(each.flow_id));
  const settled = detail.flow_record.filter((fact) => flowIds.has(fact.flow_id) && fact.verdict !== null).sort((a, b) => b.at.localeCompare(a.at))[0];
  const openPrs = detail.open_prs.filter((pr) => pr.repo === forge);
  const closedPrs = detail.closed_prs.filter((pr) => pr.repo === forge);
  const unlanded = detail.bounces.flatMap((bounce) => unlandedOf(parseBounceEnvelope(bounce.envelope))).filter((each) => each.repo === forge);
  const committed = detail.artifacts
    .filter((artifact) => artifact.kind === 'git_commit' && artifact.name === forge && artifact.branch_name)
    .sort((a, b) => (b.recorded_at ?? '').localeCompare(a.recorded_at ?? ''))[0];

  let state: string;
  let tone: Tone;
  if (landed) [state, tone] = ['landed', 'done'];
  // A turn that landed with nothing to merge leaves no landed repository behind.
  else if (settled?.verdict === 'landed') [state, tone] = ['landed · no changes', 'done'];
  else if (resolvedNoCode(detail, forge, committed)) [state, tone] = ['no code needed', 'done'];
  else if (place) {
    const raw = openWord(place.state);
    [state, tone] = [placeInLine(place) ? `in line · ${ordinal(place.position)}` : placeStateLabel(raw), placeStateTone(raw)];
  }
  else if (settled) [state, tone] = [`bounced · ${deliveryFailureLabel(settled.outcome)}`, verdictTone(settled)];
  else if (openPrs.length) [state, tone] = [detail.awaiting_external_merge ? 'awaiting merge' : 'PR open', 'idle'];
  else [state, tone] = ['not submitted', 'idle'];

  return {
    name: shortName(forge),
    forge,
    state,
    tone,
    prs: [...openPrs, ...closedPrs].map((pr) => ({ text: `#${pr.number}`, url: pr.url })),
    branch: unlanded[unlanded.length - 1]?.branch ?? committed?.branch_name ?? null,
    commit: landed ? { text: shortCommitHash(landed.commit_hash), url: landed.url } : null,
    lastAttempt: settled ? { outcome: settled.outcome === null ? '' : openWord(settled.outcome), tone: verdictTone(settled), age: formatSeenTag(settled.at, now), title: formatAbsolute(settled.at) } : null,
  };
}

function summary(detail: ChunkDetail, repos: readonly DrawerRepo[], now: number): DrawerSummary {
  const submitted = detail.flow_record.filter((fact) => fact.kind === 'submitted').sort((a, b) => a.at.localeCompare(b.at));
  const landedAt = detail.flow_record.filter((fact) => fact.kind === 'landed').sort((a, b) => b.at.localeCompare(a.at))[0]?.at ?? null;
  const first = submitted[0]?.at ?? null;
  const landedAll = repos.length > 0 && repos.every((repo) => repo.state === 'landed');
  const end = landedAll && landedAt ? Date.parse(landedAt) : now;
  return {
    attempts: new Set(submitted.map((fact) => fact.submission_id)).size,
    bounces: detail.bounces.length,
    span: first ? formatSeenTag(first, end) : null,
    spanLanded: landedAll && landedAt !== null,
    reposLanded: repos.filter((repo) => repo.state === 'landed').length,
    reposTotal: repos.length,
  };
}

/** The drawer's whole view of one chunk — `null` while its detail is unread: a block per repository, the delivery history, and a summary. */
export function deliveryDrawerView(
  detail: ChunkDetail | undefined,
  flows: readonly DeliveryFlow[],
  repositories: readonly DeliveryRepository[],
  now: number,
): DeliveryDrawerView | null {
  if (detail === undefined) return null;
  const forges = flowForges(flows, repositories);
  const repos = chunkForges(detail, forges).map((forge) => repoBlock(detail, forge, forges, now));
  return { repos, history: deliveryHistory(detail, forges, now), summary: summary(detail, repos, now) };
}
