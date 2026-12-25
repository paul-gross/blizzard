import { type ChunkLanding, partlyLanded, type WorkLine, workLines, workLinesFailure } from 'fleet/chunk-card';
import { compactBounce } from 'fleet/chunk-detail';
import { ageMs, HUMAN_COLUMN, asyncStateOf, type AsyncStateQuery, compactRef, domainChunkLane, domainStatusTone, formatAbsolute, formatWhenParts, type LaneStatus, type NamePart, openWord, runnerBoardNameParts, shortCommitHash } from 'fleet/core';
import { type KitAsyncStateValue, projectTint, toneColor, type Tone } from 'fleet/kit';

import { ordinal, placeInLine } from '../core/flow-place.model';
import { graphStepParts, STEP_RUNNER_SEP } from '../core/step-label';
import { deliveryDiagnostic, deliveryFailureLabel } from './delivery-failure-label.model';
import { endedIcon, fullyLanded, rowLandingLabel } from './delivery-landing.model';
import type { DeliveryChunk, DeliveryFlow, DeliveryFlowFact, DeliveryPr, DeliveryRepository, DeliveryWorkItems } from './delivery.domain';

/** How long a bounce keeps a chunk with no other delivery footprint in the list. */
const BOUNCE_WINDOW_MS = 24 * 60 * 60_000;

/** The delivery pipeline's stages, in order. */
export const STAGES = ['PR open', 'in line', 'landing', 'landed'] as const;

/** A chunk as every Delivery row names it: its work refs over their titles, tinted by its project. */
export interface DeliveryChunkRef {
  readonly chunkId: string;
  readonly shortId: string;
  readonly lines: readonly WorkLine[];
  /** Whether the titles are still being read, so a row holds a skeleton in their place. */
  readonly titlesPending: boolean;
  readonly tint: string | null;
  readonly projectName: string | null;
}

/** Everything the page reads, handed whole to the joins below. */
export interface DeliveryInputs {
  readonly flows: readonly DeliveryFlow[];
  /** The tenant's repositories, which name each flow's repository. */
  readonly repositories: readonly DeliveryRepository[];
  readonly chunks: readonly DeliveryChunk[];
  /** Each flow's newest record facts, newest first, by flow id. */
  readonly facts: ReadonlyMap<string, readonly DeliveryFlowFact[]>;
  readonly workItems: ReadonlyMap<string, DeliveryWorkItems>;
  readonly projectColors: ReadonlyMap<string, string> | null;
  /** Each runner's host name by runner id. */
  readonly runnerHosts: ReadonlyMap<string, string>;
  /** The clock the list is judged against — a coarse one, since only the bounce window reads it. */
  readonly now: number;
}

/** A row's hover text: its bounce's account, then why its work lines failed, or `null` for neither. */
export function deliveryHoverTitle({ bounce, chunk }: Pick<DeliveryRow, 'bounce' | 'chunk'>): string | null {
  return [bounce?.title, workLinesFailure(chunk.lines)].filter(Boolean).join('\n') || null;
}

/** A row's date: the time, with the day above it for an instant before today. */
export interface DeliveryWhen {
  /** `Yesterday`, the date (`2026/10/30`), or `null` for today. */
  readonly day: string | null;
  /** `HH:MM`. */
  readonly time: string;
  /** The absolute instant, for the hover. */
  readonly title: string;
}

/** An instant as the date column draws it — the board's own short stamps, split over two lines: the day (as
 * `formatWhen` names an older one) over the `HH:MM` it names a same-day one by. */
export function deliveryWhen(iso: string | null, now: number): DeliveryWhen | null {
  if (iso === null) return null;
  const parts = formatWhenParts(iso, new Date(now));
  if (parts.time === '') return null;
  return { day: parts.day === '' ? null : parts.day, time: parts.time, title: formatAbsolute(iso) };
}

/** A PR or commit link in a row's links column, its repository named dimly before it. */
export interface DeliveryLink {
  readonly kind: 'commit' | 'pr';
  /** The repository's short name: `blizzard`. */
  readonly repo: string;
  /** `#1795` or a short commit hash. */
  readonly text: string;
  readonly url: string | null;
  readonly title: string;
}

/** What a row's lane icon draws: a lane key and the status it is colored by. */
export interface DeliveryIcon {
  readonly lane: string;
  readonly status: LaneStatus;
}

/** The lanes that wait on a human — an in-flight chunk there keeps its own icon. */
const HUMAN_LANES: ReadonlySet<string> = new Set(HUMAN_COLUMN.lanes);

/** An in-flight chunk's icon: its own lane when terminal or waiting on a human, else the running lane's spinner. */
function inFlightIcon(chunk: DeliveryChunk): DeliveryIcon {
  const lane = domainChunkLane({ status: chunk.laneStatus, terminal: chunk.terminal });
  return chunk.terminal || HUMAN_LANES.has(lane) ? { lane, status: chunk.laneStatus } : { lane: 'running', status: 'running' };
}

/** The chunk's latest recorded bounce, as a row names it. */
export interface DeliveryBounce {
  readonly compact: ReturnType<typeof compactBounce>;
  readonly label: string;
  /** `failure`, `conflict`, `poll-timeout` — the answer that bounced it. */
  readonly cause: string;
  /** Whether the bounce's turn withdrew its submission from its flows, as the hub records it. */
  readonly withdrawn: boolean;
  /** The envelope's own account, or `null` when it gives none. */
  readonly reason: string | null;
  /** How many bounces the chunk has had. */
  readonly count: number;
  /** The full reason and the absolute instant, for the hover. */
  readonly title: string;
  /** When it happened. */
  readonly at: string;
}

/** A chunk's places in line: its best position, and every flow's position named by repository. */
export interface DeliveryLine {
  /** `#2` — the lowest position the chunk holds on any flow. */
  readonly best: string;
  /** `2nd on blizzard · 1st on blizzard-context` — only when it is in line on more than one flow. */
  readonly perRepo: string | null;
}

/** One chunk's row in the Delivery list. */
export interface DeliveryRow {
  readonly chunk: DeliveryChunkRef;
  /** When it landed, else its latest flow fact; `null` when no instant is known. The view draws it with
   * {@link deliveryWhen} against the live clock. */
  readonly at: string | null;
  /** The furthest stage reached, an index into {@link STAGES}; `-1` for none. */
  readonly stage: number;
  /** The chunk's latest recorded bounce while it stands out of line ({@link chunkBounce}), else `null`. */
  readonly bounce: DeliveryBounce | null;
  /** Its places in line, or `null` when it holds none. */
  readonly line: DeliveryLine | null;
  /** `graph/node · host/runner` — the runner part only while one holds the chunk; empty for neither. */
  readonly step: readonly NamePart[];
  /** Some but not all of its repos landed, else `null` — still to land while delivering, never to land once ended. */
  readonly landing: ChunkLanding | null;
  /** It ended (done or stopped) with a repo never landed: listed with the finished, though not at the landed stage. */
  readonly ended: boolean;
  /** In flight: its open PRs, then the commits of any repo already landed. Landed: its commits, then its merged PRs. */
  readonly links: readonly DeliveryLink[];
  /** The lane and status the row's status icon draws. */
  readonly icon: DeliveryIcon;
  /** The row's left-edge color: the failure tone for a bounce, else its status's tone, done's for a landed chunk. */
  readonly statusColor: string;
}

/** The ids of every flow read. */
export function flowIds(flows: readonly DeliveryFlow[]): readonly string[] {
  return flows.map((flow) => flow.flow_id);
}

/** The chunk ids whose titles the page reads: every chunk that can hold a row — any delivery footprint, an awaited
 * merge, a fact on a flow, or a recorded bounce — and every running chunk, the next to reach a flow. */
export function deliveryChunkIds(chunks: readonly DeliveryChunk[], facts: DeliveryInputs['facts']): readonly string[] {
  const onFlow = new Set([...facts.values()].flat().map((fact) => fact.chunk_id));
  return chunks
    .filter(
      (chunk) =>
        chunk.landed ||
        chunk.open_prs.length > 0 ||
        chunk.flow_places.length > 0 ||
        chunk.awaiting_external_merge ||
        onFlow.has(chunk.chunk_id) ||
        chunk.latest_bounce !== null ||
        chunk.laneStatus === 'running',
    )
    .map((chunk) => chunk.chunk_id);
}

function chunkRef(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryChunkRef {
  const view = inputs.workItems.get(chunk.chunk_id);
  const color = inputs.projectColors?.get(chunk.project_id ?? '');
  return {
    chunkId: chunk.chunk_id,
    shortId: compactRef(chunk.chunk_id),
    lines: workLines(chunk.work_refs, view),
    titlesPending: view === undefined,
    tint: projectTint(color),
    projectName: chunk.project_name,
  };
}

/**
 * A chunk's current bounce, from the hub's record of it: its latest bounce, while the chunk holds no place on any flow
 * and has not landed — a place means it was resubmitted after the bounce and is back in line, so the bounce is
 * history. A chunk with no other delivery footprint keeps it only for {@link BOUNCE_WINDOW_MS}.
 */
function chunkBounce(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryBounce | null {
  const latest = chunk.latest_bounce;
  if (latest === null || fullyLanded(chunk) || chunk.flow_places.length > 0) return null;
  const footprint = chunk.open_prs.length > 0 || chunk.awaiting_external_merge || partlyLanded(chunk.landed_count, chunk.landing_total) !== null;
  const age = ageMs(latest.recorded_at, inputs.now);
  if (!footprint && (age === null || age >= BOUNCE_WINDOW_MS)) return null;
  const cause = openWord(latest.cause);
  const compact = compactBounce(latest.envelope, cause);
  const reason = compact.reason;
  return {
    compact,
    label: deliveryFailureLabel(latest.cause),
    cause,
    withdrawn: latest.withdrawn,
    reason,
    count: chunk.bounce_count,
    at: latest.recorded_at,
    title: [deliveryDiagnostic(compact.full, cause), latest.withdrawn ? 'withdrawn' : null, formatAbsolute(latest.recorded_at)].filter((part) => part !== null).join('\n'),
  };
}

/** The chunk's latest turn that judged its submission, on any flow, or `undefined` for none. */
function latestVerdict(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryFlowFact | undefined {
  return chunkFacts(chunk.chunk_id, inputs.facts).find((fact) => fact.verdict !== null);
}

/** The furthest pipeline stage a chunk has reached across its repositories — landed only once no repo is left to land,
 * where a turn that landed with nothing to merge counts as landed, though it leaves no landed repository behind. While
 * a repo is left, the stage is the furthest the repos still to land have reached. */
function chunkStage(chunk: DeliveryChunk, inputs: DeliveryInputs): number {
  const places = chunk.flow_places;
  if (chunk.landed_count >= chunk.landing_total && (chunk.landed_repos.length > 0 || latestVerdict(chunk, inputs)?.verdict === 'landed')) return 3;
  if (places.some((place) => place.state === 'landing')) return 2;
  if (places.length > 0) return 1;
  if (chunk.open_prs.length > 0 || chunk.awaiting_external_merge) return 0;
  return -1;
}

/** The chunk's facts across every flow, newest first. */
function chunkFacts(chunkId: string, facts: DeliveryInputs['facts']): readonly DeliveryFlowFact[] {
  return [...facts.values()].flat().filter((fact) => fact.chunk_id === chunkId).sort((a, b) => b.at.localeCompare(a.at));
}

/** The name a flow's repository goes by: the repository's own name, else the place's, else the flow's resource. */
function flowRepoName(flowId: string, fallback: string, inputs: DeliveryInputs): string {
  const flow = inputs.flows.find((each) => each.flow_id === flowId);
  const repository = flow ? inputs.repositories.find((each) => each.repository_id === flow.repository_id) : undefined;
  return repository?.name ?? fallback;
}

/** A chunk's places in line — every place that is neither landing nor parked off the line — or `null` for none. */
export function chunkLine(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryLine | null {
  const places = chunk.flow_places
    .filter(placeInLine)
    .sort((a, b) => a.position - b.position);
  const best = places[0];
  if (!best) return null;
  return {
    best: `#${best.position}`,
    perRepo:
      places.length > 1
        ? places.map((place) => `${ordinal(place.position)} on ${flowRepoName(place.flow_id, place.repository_name ?? place.repository_slug ?? place.resource, inputs)}`).join(' · ')
        : null,
  };
}

/** The short name of a forge-side `owner/repo`. */
function repoName(forge: string): string {
  return forge.split('/').pop() ?? forge;
}

function prLink(pr: DeliveryPr): DeliveryLink {
  return { kind: 'pr', repo: repoName(pr.repo), text: `#${pr.number}`, url: pr.url, title: `${pr.repo}#${pr.number}` };
}

/** `graph/node · host/runner`, the runner part only while one holds the chunk. */
function stepLine(chunk: DeliveryChunk, inputs: DeliveryInputs): readonly NamePart[] {
  const node = chunk.current_node_name ?? chunk.current_node_id;
  const step = node || chunk.terminal ? graphStepParts({ status: openWord(chunk.laneStatus), graphId: chunk.graph_id, graphName: chunk.graph_name, nodeId: chunk.current_node_id, node: node ?? '' }, 'delivery') : [];
  const runner = chunk.runner_id ? runnerBoardNameParts(chunk.runner_id, chunk.runner_name, inputs.runnerHosts.get(chunk.runner_id)) : [];
  return step.length && runner.length ? [...step, { text: STEP_RUNNER_SEP }, ...runner] : [...step, ...runner];
}

/** The commit each landed repository carries, as a row links it. */
function commitLinks(chunk: DeliveryChunk): DeliveryLink[] {
  return chunk.landed_repos.map((landed) => ({
    kind: 'commit' as const,
    repo: repoName(landed.repo),
    text: shortCommitHash(landed.commit_hash),
    url: landed.url,
    title: `${landed.repo} ${landed.commit_hash}`,
  }));
}

function inFlightRow(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryRow | null {
  const bounce = chunkBounce(chunk, inputs);
  const stage = chunkStage(chunk, inputs);
  const landing = partlyLanded(chunk.landed_count, chunk.landing_total);
  if (stage < 0 && !bounce && !landing) return null;
  return {
    chunk: chunkRef(chunk, inputs),
    at: chunkFacts(chunk.chunk_id, inputs.facts)[0]?.at ?? null,
    stage,
    bounce,
    landing,
    ended: false,
    line: chunkLine(chunk, inputs),
    step: stepLine(chunk, inputs),
    links: [...chunk.open_prs.map(prLink), ...commitLinks(chunk)],
    icon: inFlightIcon(chunk),
    statusColor: toneColor(bounce ? 'stale' : domainStatusTone(openWord(chunk.laneStatus))),
  };
}

function landedRow(chunk: DeliveryChunk, inputs: DeliveryInputs): DeliveryRow {
  const facts = chunkFacts(chunk.chunk_id, inputs.facts);
  const landedAt = (facts.find((fact) => fact.kind === 'landed') ?? facts.find((fact) => fact.verdict === 'landed'))?.at;
  return {
    chunk: chunkRef(chunk, inputs),
    at: landedAt ?? chunk.completed_at ?? null,
    stage: STAGES.length - 1,
    bounce: null,
    landing: null,
    ended: false,
    line: null,
    step: stepLine(chunk, inputs),
    links: [...commitLinks(chunk), ...chunk.closed_prs.map(prLink)],
    icon: { lane: 'done', status: 'done' },
    statusColor: toneColor(domainStatusTone('done')),
  };
}

/** A chunk that ended — done or stopped — with a repo it never landed: its in-flight row, ended, its merged PRs too. */
function endedRow(chunk: DeliveryChunk, row: DeliveryRow): DeliveryRow {
  return { ...row, at: chunk.completed_at ?? row.at, bounce: null, line: null, ended: true, links: [...row.links, ...chunk.closed_prs.map(prLink)], icon: endedIcon(chunk), statusColor: toneColor('idle') };
}

/** The page's list in two runs, by the hub's repository-landing count, not the latest turn's verdict. */
export interface DeliveryList {
  readonly delivering: readonly DeliveryRow[];
  readonly delivered: readonly DeliveryRow[];
}

/** Newest first by date; a row with no known instant sorts last. */
function byDate(a: DeliveryRow, b: DeliveryRow): number {
  return (b.at ?? '').localeCompare(a.at ?? '');
}

/**
 * The page's list, a row per chunk with any delivery footprint: chunks with a repo still to land first — a partly
 * landed chunk among them — then the finished: chunks landed with none left, and chunks that ended with some never
 * landed. A no-change landed turn, or one whose repos all needed no code, reaches the landed stage with no landing.
 */
export function deliveryList(inputs: DeliveryInputs): DeliveryList {
  const delivering: DeliveryRow[] = [];
  const delivered: DeliveryRow[] = [];
  for (const chunk of inputs.chunks) {
    const finished = fullyLanded(chunk) || chunkStage(chunk, inputs) === STAGES.length - 1;
    const row = finished ? landedRow(chunk, inputs) : inFlightRow(chunk, inputs);
    if (row) (finished || chunk.terminal ? delivered : delivering).push(!finished && chunk.terminal ? endedRow(chunk, row) : row);
  }
  return { delivering: delivering.sort(byDate), delivered: delivered.sort(byDate) };
}

/**
 * The list's read state: loading until the flows, the chunks, and the first of the flows' records are read — a flow
 * whose record is read later fills in where it stands rather than returning the list to its skeleton — then the
 * reads' error, else empty for a list with no row.
 */
export function deliveryState(
  queries: readonly AsyncStateQuery[],
  facts: { readonly facts: ReadonlyMap<string, unknown>; readonly pending: boolean },
  list: DeliveryList,
): KitAsyncStateValue {
  if (facts.pending && facts.facts.size === 0) return 'loading';
  return asyncStateOf(queries, list.delivering.length + list.delivered.length === 0);
}

/** The listed row for a chunk id, or `null` when the list holds none. */
export function findRow(list: DeliveryList, chunkId: string | null): DeliveryRow | null {
  if (chunkId === null) return null;
  return [...list.delivering, ...list.delivered].find((row) => row.chunk.chunkId === chunkId) ?? null;
}

/** The selection a row's pick leaves: the row, or nothing when it was already selected. */
export function toggledSelection(current: string | null, picked: string): string | null {
  return current === picked ? null : picked;
}

/** The stage a phone's card names: a bounce, its place in line, or the furthest stage reached — a partly landed chunk's
 * count before either of the first two, and in place of the last for one that ended partly landed. */
export function cardStageLabel(row: DeliveryRow): string {
  const landing = rowLandingLabel(row);
  const line = row.stage === 1 && row.line ? `in line ${row.line.best}` : null;
  const rest = row.bounce ? `${row.bounce.label}${row.bounce.withdrawn ? ' · withdrawn' : ''}` : line;
  if (landing) return rest ? `${landing} · ${rest}` : landing;
  return rest ?? (row.stage >= 0 ? STAGES[row.stage] : 'no stage');
}

/** The tone a row's stage is drawn in, on the phone card and the desktop list alike: a bounce stale, a chunk that ended
 * partly landed idle, one still delivering waiting, a landing done, any other stage reached in progress (`spawning`), no stage idle. */
export function stageTone(row: DeliveryRow): Tone {
  if (row.bounce) return 'stale';
  if (row.ended) return 'idle';
  if (row.stage === STAGES.length - 1) return 'done';
  if (row.landing) return 'waiting';
  return row.stage >= 0 ? 'spawning' : 'idle';
}

/** The colour a row's stage is drawn in — {@link stageTone}'s. */
export function cardStageColor(row: DeliveryRow): string {
  return toneColor(stageTone(row));
}
