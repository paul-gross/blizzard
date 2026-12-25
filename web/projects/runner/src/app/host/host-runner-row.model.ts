import { compactRef, harnessName, openWord, type RunnerSubscription } from 'fleet/core';
import { type UnenforceableGate } from 'fleet/host';
import { type BeaconTone, type Tone } from 'fleet/kit';

import type { MachineChunkRow } from '../core/chunk-rows.model';
import type { HostRunner } from '../core/host-runner.domain';
import { runnerStateWord } from '../core/host-runner.model';
import type { PanelProject, RunnerOwner } from '../core/panel-reads.model';
import { slugForEntry, unreachableNotices } from '../core/panel-reads.model';
import { hubLink, identityRefusal, runnerLight } from '../core/runner-health.model';
import type { DashboardStatus, HarnessHealth, IdentityVerdict, RunnerCapacities, RunnerStatus } from '../core/runner-status.domain';
import { throttleLines, throttleSummary, type ThrottleLine } from '../core/throttle.model';

/** One binding of a runner: the project it serves in one workspace, and its agents in use of those it declares. */
export interface HostRunnerBinding {
  readonly key: string;
  readonly projectName: string;
  /** The project's colour for its swatch, `null` where the hub names none. */
  readonly color: string | null;
  readonly workspaceId: string;
  /** Its agents in use, `null` until the runner's slot accounting has been read. */
  readonly used: number | null;
  readonly agents: number;
}

/** One harness the runner binds, as its own health check found it. */
export interface HostRunnerHarness {
  readonly harnessId: string;
  readonly name: string;
  readonly version: string | null;
  readonly available: boolean;
  /** The versions the runner admits, for the badge's tooltip. */
  readonly admitted: string | null;
  /** Why it is unavailable, `null` while it is available. */
  readonly cause: string | null;
  /** The limits the harness declares of itself — standing, not faults — for a hover beside it. */
  readonly degradations: readonly string[];
}

/** A badge on a runner's State line. */
export interface HostRunnerBadge {
  readonly label: string;
  readonly tone: Tone;
  readonly title: string | null;
}

/** The runner's link to its hub. */
export interface HostRunnerHub {
  readonly endpoint: string;
  readonly reachable: boolean;
  /** The link badge: the runner's one hub, connected or not. */
  readonly link: { readonly label: string; readonly tone: Tone };
  readonly lastContactAt: string | null;
  readonly buffered: number;
  /** The hub's own version, `null` until a registration has answered. */
  readonly hubVersion: string | null;
  /** "admits 0.2 – 0.3" — the runner versions the hub's window admits, `null` until it names one. */
  readonly window: string | null;
  /** Why the hub will not take the runner's work, `null` while its token checks out or goes unchecked. */
  readonly refusal: HostRunnerBadge | null;
}

/** A chunk the runner holds: still running, parked, or waiting on a human. */
export interface HostRunnerChunk {
  readonly chunkId: string;
  readonly ref: string;
  readonly projectName: string | null;
  readonly color: string | null;
  readonly node: string;
  readonly status: { readonly label: string; readonly tone: Tone };
}

/** One runner on the host page, every value resolved for display. */
export interface HostRunnerRow {
  readonly key: string;
  readonly runnerId: string | null;
  readonly name: string;
  readonly ref: string | null;
  readonly tone: BeaconTone;
  readonly halted: boolean;
  /** "Claude Code · 24 agents · 7 busy" — its harnesses, then its agents. */
  readonly summary: string | null;
  readonly lastTickAt: string | null;
  readonly bindings: readonly HostRunnerBinding[];
  /** The subscriptions the runner spends, by name. */
  readonly spends: readonly string[];
  readonly harnesses: readonly HostRunnerHarness[];
  readonly gates: readonly string[];
  readonly unenforceableGates: readonly UnenforceableGate[];
  readonly throttle: { readonly summary: string; readonly lines: readonly ThrottleLine[] } | null;
  readonly hub: HostRunnerHub | null;
  /** What the runner cannot act on — entries naming one project twice, environments held under no binding. */
  readonly problems: readonly string[];
  readonly state: readonly HostRunnerBadge[];
  readonly held: readonly HostRunnerChunk[];
  /** Whether its held chunks are still loading — no count, and no WORKING or IDLE claim, until they land. */
  readonly heldPending: boolean;
  /** Whether its chunks could not be read — `held` is then at best its earlier answer, so no count, no WORKING or IDLE
   * claim, and never "holds no chunks". */
  readonly heldUnread: boolean;
  /** One line per read of the runner that failed, saying what is missing or may be stale. */
  readonly notices: readonly string[];
}

/** The identity refusal as a badge on the runner's hub line; `null` while the identity checks out or goes unchecked. */
function refusal(identity: IdentityVerdict | null | undefined): HostRunnerBadge | null {
  const found = identityRefusal(identity);
  return found && { label: found.label, tone: found.tone, title: found.title };
}

/** The runner's bindings, the host's declaration joined to the runner's own slot accounting and its projects' names. */
function bindings(
  runner: HostRunner,
  capacities: RunnerCapacities | undefined,
  projects: readonly PanelProject[],
): readonly HostRunnerBinding[] {
  return runner.bindings.map((binding) => {
    const used = capacities?.bindings.find(
      (capacity) => capacity.project === binding.project && capacity.workspace_id === binding.workspace_id,
    )?.used;
    const slug = slugForEntry(projects, binding.project);
    const project = projects.find((candidate) => candidate.slug === slug);
    return {
      key: `${binding.project}@${binding.workspace_id}`,
      projectName: project?.name ?? binding.project,
      color: project?.color ?? null,
      workspaceId: binding.workspace_id,
      used: capacities ? (used ?? 0) : null,
      agents: binding.agents,
    };
  });
}

function harnesses(health: readonly HarnessHealth[]): readonly HostRunnerHarness[] {
  return health.map((harness) => ({
    harnessId: harness.harness_id,
    name: harnessName(harness.harness_id),
    version: harness.version,
    available: harness.available,
    admitted: harness.admitted_range,
    cause: harness.cause,
    degradations: harness.degradations,
  }));
}

function problems(status: RunnerStatus | null | undefined): readonly string[] {
  return [
    ...(status?.routing_conflicts ?? []).map(
      (conflict) => `${conflict.entries.join(', ')} all name ${conflict.project_id} — claiming nothing until one is removed`,
    ),
    ...(status?.unmatched_bindings ?? []).map(
      (held) => `${held.environment_id} holds ${compactRef(held.chunk_id)} under no binding this runner declares`,
    ),
  ];
}

/** The hover text of a non-serving runner's state badge. */
function stateTitle(runner: HostRunner): string | null {
  if (runner.state === 'starting') return 'Added — the host starts it at its next tick';
  if (runner.state === 'retired') return null;
  const failure = runner.state === 'start_failed' ? runner.start_failure : null;
  return failure ? `${openWord(failure.step)}: ${failure.error}` : runner.halted_reasons.join('; ') || null;
}

function stateBadges(
  runner: HostRunner,
  status: RunnerStatus | null | undefined,
  held: number | null,
): readonly HostRunnerBadge[] {
  const word = runnerStateWord(runner.state);
  if (word) return [{ ...word, title: stateTitle(runner) }];
  const pause = status?.pause ?? runner.pause;
  const badges: HostRunnerBadge[] = [];
  if (status && !status.hub.reachable) badges.push({ label: 'HUB UNREACHABLE', tone: hubLink(0, 1).tone, title: status.hub.endpoint });
  if (pause?.local) {
    badges.push({ label: 'PAUSED HERE', tone: 'idle', title: pause.local_reason ?? 'Paused on this runner — no new claims' });
  }
  if (pause?.hub) badges.push({ label: 'HUB PAUSED', tone: 'waiting', title: 'Paused by the hub — no new claims' });
  if (badges.length === 0 && held !== null) {
    badges.push({ label: held > 0 ? 'WORKING' : 'IDLE', tone: held > 0 ? 'running' : 'idle', title: null });
  }
  return badges;
}

/** "Claude Code · 24 agents · 7 busy". */
function summary(runner: HostRunner, health: readonly HostRunnerHarness[]): string | null {
  const parts = health.map((harness) => harness.name);
  const agents = runner.max_agents;
  if (agents > 0) parts.push(`${agents} ${agents === 1 ? 'agent' : 'agents'}`, `${runner.agents_in_use} busy`);
  return parts.length === 0 ? null : parts.join(' · ');
}

/** The reads one {@link HostRunnerRow} folds, each keyed by runner id. */
export interface HostRunnerReads {
  readonly dashboards: ReadonlyMap<string, DashboardStatus>;
  readonly projects: ReadonlyMap<string, readonly PanelProject[]>;
  readonly subscriptions: readonly RunnerSubscription[];
  /** Every chunk across the runners, as the board folds them. */
  readonly chunks: readonly MachineChunkRow[];
  /** Whether the chunks are still loading, so no runner claims it holds none. */
  readonly chunksPending: boolean;
  /** The runners whose chunks could not be read. */
  readonly unreadChunks: readonly string[];
  /** The runners whose dashboard could not be read. */
  readonly unreadDashboards: readonly string[];
}

/** The lines `runner`'s row owes for its failed reads — its chunks "aren't shown" unless `held` still has earlier ones,
 * its status likewise unless an earlier dashboard is `reported`. */
function readNotices(runner: HostRunner, reads: HostRunnerReads, held: boolean, reported: boolean): readonly string[] {
  const id = runner.runner_id;
  if (id === null) return [];
  const owner: RunnerOwner = { runnerId: id, name: runner.name, label: runner.name };
  const notice = (unread: readonly string[], shown: boolean, noun: string) =>
    unread.includes(id) ? unreachableNotices([id], [owner], shown ? [{ owner }] : [], false, noun) : [];
  return [...notice(reads.unreadDashboards, reported, 'status readings'), ...notice(reads.unreadChunks, held, 'chunks')];
}

/** One {@link HostRunnerRow} per runner the host serves or holds halted, in wire order. */
export function hostRunnerRows(runners: readonly HostRunner[], reads: HostRunnerReads): readonly HostRunnerRow[] {
  return runners.map((runner, index) => {
    const id = runner.runner_id;
    const dashboard = id === null ? undefined : reads.dashboards.get(id);
    const status = dashboard?.runner;
    const throttle = status?.throttle ?? runner.throttle;
    const health = harnesses(dashboard?.harness_health ?? []);
    const held = reads.chunks
      .filter((chunk) => chunk.lease.owner.runnerId === id && chunk.lane !== 'done')
      .map((chunk) => ({
        chunkId: chunk.lease.chunk_id,
        ref: compactRef(chunk.lease.chunk_id),
        projectName: chunk.projectName,
        color: chunk.projectColor,
        node: chunk.lease.node_name,
        status: chunk.status,
      }));
    const heldUnread = id !== null && reads.unreadChunks.includes(id);
    return {
      key: id ?? `${runner.name}#${index}`,
      runnerId: id,
      name: runner.name,
      ref: id === null ? null : compactRef(id),
      tone: runnerLight(runner, status),
      halted: runner.state !== 'serving',
      summary: summary(runner, health),
      lastTickAt: status?.last_tick_at ?? null,
      bindings: bindings(runner, status?.capacities, id === null ? [] : (reads.projects.get(id) ?? [])),
      spends: id === null ? [] : reads.subscriptions.filter((sub) => sub.spenders?.includes(id)).map((sub) => sub.name),
      harnesses: health,
      gates: status?.gates ?? [],
      unenforceableGates: status?.unenforceable_gates ?? [],
      throttle: throttle ? { summary: throttleSummary(throttle), lines: throttleLines(throttle) } : null,
      hub: status
        ? {
            endpoint: status.hub.endpoint,
            reachable: status.hub.reachable,
            link: hubLink(status.hub.reachable ? 1 : 0, 1),
            lastContactAt: status.hub.last_contact_at,
            buffered: status.hub.buffer_depth,
            hubVersion: status.hub.hub_version,
            window: status.hub.window ? `admits ${status.hub.window.floor} – ${status.hub.window.ceiling}` : null,
            refusal: refusal(status.identity),
          }
        : null,
      problems: problems(status),
      state: stateBadges(runner, status, reads.chunksPending || heldUnread ? null : held.length),
      held,
      heldPending: reads.chunksPending,
      heldUnread,
      notices: readNotices(runner, reads, held.length > 0, dashboard !== undefined),
    };
  });
}
