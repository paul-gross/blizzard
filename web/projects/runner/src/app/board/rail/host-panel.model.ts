import type { BeaconTone } from 'fleet/kit';

import type { HostRunner, HostRunnerBinding } from '../../core/host-runner.domain';
import { runnerStateWord, type RunnerStateWord } from '../../core/host-runner.model';
import type { PauseState } from '../../core/pause-state.domain';
import { type RunnerDashboard, type RunnerOwner, unreachableNotices } from '../../core/panel-reads.model';
import type { RunnerCapacities, RunnerStatus } from '../../core/runner-status.domain';
import { runnerLight } from '../../core/runner-health.model';

/** One binding of a runner: the project it serves in one workspace, and its agents in use of those it declares. */
export interface HostPanelBinding {
  readonly key: string;
  /** The project entry, with the workspace beside it only when the runner binds more than one workspace. */
  readonly label: string;
  /** Its agents in use, `null` until the runner's slot accounting has been read. */
  readonly used: number | null;
  readonly agents: number;
}

/** One runner on the host panel: its light, its bindings' agents in use, and its brakes. */
export interface HostPanelRunner {
  readonly key: string;
  readonly runnerId: string | null;
  readonly name: string;
  /** The runner's light, as {@link runnerLight} reads it. */
  readonly tone: BeaconTone;
  readonly halted: boolean;
  /** The badge naming a non-serving runner's state, as {@link runnerStateWord} words it — `null` while it serves. */
  readonly badge: RunnerStateWord | null;
  readonly haltedReasons: readonly string[];
  readonly agentsInUse: number;
  readonly maxAgents: number;
  /** One line per binding, in declaration order — empty for a runner that declares none, which shows its one total. */
  readonly bindings: readonly HostPanelBinding[];
  /** The runner's own brake, worded for its glyph's tooltip; `null` while it is off. */
  readonly localPause: string | null;
  readonly hubPaused: boolean;
}

/** A runner's brake in operator words for its glyph, or `null` while its own brake is off. */
function localPauseText(
  pause: PauseState | null | undefined,
): string | null {
  if (!pause?.local) return null;
  return pause.local_reason
    ? `Paused here: ${pause.local_reason}`
    : 'Paused here — no new claims';
}

/** A runner's binding lines: each binding the host declares for it, its agents in use read off the runner's own
 * slot accounting (`capacities`, `undefined` until that read lands, when no binding has a count; a binding it does not name reads 0). */
function bindingLines(
  bindings: readonly HostRunnerBinding[],
  capacities: RunnerCapacities | undefined,
): readonly HostPanelBinding[] {
  const manyWorkspaces =
    new Set(bindings.map((binding) => binding.workspace_id)).size > 1;
  return bindings.map((binding) => {
    const used = capacities?.bindings?.find(
      (capacity) =>
        capacity.project === binding.project &&
        capacity.workspace_id === binding.workspace_id,
    )?.used;
    return {
      key: `${binding.project}@${binding.workspace_id}`,
      label: manyWorkspaces
        ? `${binding.project} · ${binding.workspace_id}`
        : binding.project,
      used: capacities ? (used ?? 0) : null,
      agents: binding.agents,
    };
  });
}

/** One {@link HostPanelRunner} per runner the host serves or holds halted, in wire order, each judged by its own
 * `statuses` read (by runner id): its light, its brakes, and each serving runner's bindings off its slot accounting. */
export function hostPanelRunners(
  runners: readonly HostRunner[],
  statuses: ReadonlyMap<string, RunnerStatus>,
): readonly HostPanelRunner[] {
  return runners.map((runner, index) => {
    const status = statuses.get(runner.runner_id ?? '');
    const pause = status?.pause ?? runner.pause;
    const halted = runner.state !== 'serving';
    const localPause = halted ? null : localPauseText(pause);
    const hubPaused = !halted && (pause?.hub ?? false);
    return {
      key: runner.runner_id ?? `${runner.name}#${index}`,
      runnerId: runner.runner_id,
      name: runner.name,
      tone: runnerLight(runner, status),
      halted,
      badge: runnerStateWord(runner.state),
      haltedReasons: halted ? runner.halted_reasons : [],
      agentsInUse: runner.agents_in_use,
      maxAgents: runner.max_agents,
      bindings: halted
        ? []
        : bindingLines(runner.bindings, status?.capacities),
      localPause,
      hubPaused,
    };
  });
}

/** `runners` narrowed to the one named `name` on the host, every one for `null`. */
export function runnersNamed<Runner extends Pick<HostRunner, 'name'>>(
  runners: readonly Runner[],
  name: string | null,
): readonly Runner[] {
  return name === null ? runners : runners.filter((runner) => runner.name === name);
}

/** Each runner's own status by runner id, off its dashboard. */
export function statusesByRunner(
  dashboards: readonly RunnerDashboard[],
): ReadonlyMap<string, RunnerStatus> {
  return new Map(
    dashboards.flatMap((entry) => (entry.dashboard.runner ? [[entry.owner.runnerId, entry.dashboard.runner] as const] : [])),
  );
}

/** Each runner's own status by runner id, off its dashboard — none for a runner in `unread`, whose retained reading
 * would otherwise pass for current. */
export function currentStatuses(
  dashboards: readonly RunnerDashboard[],
  unread: readonly string[],
): ReadonlyMap<string, RunnerStatus> {
  return statusesByRunner(dashboards.filter((entry) => !unread.includes(entry.owner.runnerId)));
}

/** The panel's line for each runner among `owners` (those the Runner filter leaves) whose dashboard is `unread` —
 * its readings never shown ({@link currentStatuses}), whether or not every read failed. */
export function statusNotices(unread: readonly string[], owners: readonly RunnerOwner[], allFailed: boolean): readonly string[] {
  const covered = unread.filter((id) => owners.some((owner) => owner.runnerId === id));
  return unreachableNotices(covered, owners, [], allFailed, 'status readings');
}
