import type { Tone } from 'fleet/kit';

import type { RunnerDashboard } from '../../core/panel-reads.model';
import { identityRefusal } from '../../core/runner-health.model';
import type { FleetSummary } from '../../core/runner-status.domain';

/** Something about one runner's link the operator has to act on. */
export interface HubIssue {
  readonly key: string;
  readonly runner: string;
  readonly text: string;
  /** The remedy or the hub's reason, for the line's hover. */
  readonly title: string | null;
  /** The line's colour: `stale` for a dead link, `needs` for a refusal or conflict, `idle` for a state read raw. */
  readonly tone: Tone;
}

/** The host's runners' hub links folded into one reading — the hub, whether they reach it, and only what is wrong. */
export interface HubSummary {
  /** The hub the runners report to — the first runner's, the host naming one hub for all of them. */
  readonly endpoint: string | null;
  /** The runners whose latest read says they reach the hub — one whose read failed is not among them. */
  readonly reachable: number;
  /** Every runner read, and every one that could not be. */
  readonly total: number;
  /** The newest contact any runner made, `null` before any. */
  readonly lastContactAt: string | null;
  /** Events every runner holds for the hub, summed. */
  readonly buffered: number;
  readonly issues: readonly HubIssue[];
}

/** Folds every runner's dashboard into one {@link HubSummary}; `null` before any dashboard lands. `unread` names the
 * runners whose read failed: one may still have an earlier dashboard among `dashboards`, and is counted once either way. */
export function hubSummary(dashboards: readonly RunnerDashboard[], unread: readonly string[] = []): HubSummary | null {
  const statuses = dashboards.flatMap(({ owner, dashboard }) => (dashboard.runner ? [{ owner, status: dashboard.runner }] : []));
  if (statuses.length === 0) return null;
  const issues: HubIssue[] = [];
  for (const { owner, status } of statuses) {
    if (!status.hub.reachable) {
      issues.push({ key: `${owner.runnerId}:link`, runner: owner.label, text: 'cannot reach the hub', title: status.hub.endpoint, tone: 'stale' });
    }
    const refusal = identityRefusal(status.identity);
    if (refusal) {
      issues.push({ key: `${owner.runnerId}:identity`, runner: owner.label, text: refusal.issue, title: refusal.title, tone: refusal.tone });
    }
    for (const conflict of status.routing_conflicts) {
      issues.push({
        key: `${owner.runnerId}:conflict:${conflict.project_id}`,
        runner: owner.label,
        text: `${conflict.entries.join(', ')} name one project — claiming nothing`,
        title: conflict.project_id,
        tone: 'needs',
      });
    }
  }
  const contacts = statuses.flatMap(({ status }) => (status.hub.last_contact_at ? [status.hub.last_contact_at] : [])).sort();
  return {
    endpoint: statuses[0].status.hub.endpoint,
    reachable: statuses.filter(({ owner, status }) => status.hub.reachable && !unread.includes(owner.runnerId)).length,
    total: new Set([...statuses.map(({ owner }) => owner.runnerId), ...unread]).size,
    lastContactAt: contacts.at(-1) ?? null,
    buffered: statuses.reduce((sum, { status }) => sum + status.hub.buffer_depth, 0),
    issues,
  };
}

/** The fleet counts the first runner whose read carries them reports, `null` while none does. A runner in `unread` has
 * only an earlier answer left, so its counts are passed over. */
export function latestFleetSummary(dashboards: readonly RunnerDashboard[], unread: readonly string[] = []): FleetSummary | null {
  return dashboards.find(({ owner, dashboard }) => dashboard.fleet_summary != null && !unread.includes(owner.runnerId))?.dashboard.fleet_summary ?? null;
}
