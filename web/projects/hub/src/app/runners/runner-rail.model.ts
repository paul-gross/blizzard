import { hubSubscriptionPaces, type SubscriptionLine, subscriptionLine, type SubscriptionPace } from 'fleet/host';

import { fleetIdOf } from '../core/runners.domain';
import type { ConsolidatedSubscription } from '../core/subscriptions.domain';
import { type ConnectionLight, runnerLight } from './connection-status.model';
import { busyAgents, declaredAgents, type HostGroups } from './host-rows.model';
import type { RunnerRow } from './runner-rows.model';

/** A used-over-total gauge, named for what it gauges. */
export interface Gauge {
  readonly name: string;
  readonly used: number;
  readonly total: number;
}

/** One runner on the rail: the row, its light, the Fleet tab selection that opens it, and one
 * agent gauge per project it binds. */
export interface RailRow {
  readonly row: RunnerRow;
  readonly light: ConnectionLight;
  /** Its host's id when it sits under a host card, else its own — the Fleet tab selects hosts and host-less runners. */
  readonly fleetId: string;
  /** Empty when the runner declares no bindings, as a host-less runner has none. */
  readonly agents: readonly Gauge[];
}

/** What the board's rail draws: one line per distinct subscription, and one line group per runner. */
export interface RailVm {
  readonly subscriptions: readonly RailSubscription[];
  readonly rows: readonly RailRow[];
  /** The runners and env strips again, grouped by host in card order, the host-less in a trailing group. */
  readonly groups: readonly RailGroup[];
}

/** One host's slice of the rail: its runners, then its environment strips. */
export interface RailGroup {
  readonly key: string;
  /** The host's name, or `unhosted` for the trailing group of host-less runners. */
  readonly label: string;
  /** The host's id, linking its heading to the host's detail; `null` for the unhosted group. */
  readonly hostId: string | null;
  readonly rows: readonly RailRow[];
  readonly envs: readonly Gauge[];
}

/**
 * One environment gauge per pool: each host workspace, then each host-less runner's own pool,
 * named for its workspace. A pool reporting no capacity, or a zero one, draws no gauge.
 */
export function envGauges(groups: HostGroups<RunnerRow>): readonly Gauge[] {
  const gauges: Gauge[] = [];
  for (const { card } of groups.cards) {
    for (const ws of card.workspaces) {
      if (!ws.capacity) continue;
      gauges.push({ name: ws.workspaceId ?? card.hostName, used: ws.inUse, total: ws.capacity });
    }
  }
  for (const row of groups.hostless) {
    if (!row.env_capacity) continue;
    gauges.push({ name: row.workspace_id ?? row.runner_name, used: row.used, total: row.env_capacity });
  }
  return gauges;
}

/** One subscription line on the rail: one owner's reading, or — once {@link consolidateLines} folds the owners
 * sharing one account — the hub's pick of that account's reading. */
export interface RailSubscription extends SubscriptionLine {
  /** Unique per host and slug (or per host-less runner and slug) — the list's track key. */
  readonly key: string;
  /** The hosts the reading belongs to, comma-joined; `null` for a host-less runner's own, or a consolidated line
   * no host is a member of. */
  readonly hostName: string | null;
}

/**
 * One line per subscription per host, then per host-less runner, in first-seen order — before consolidation, a
 * lapsed login on one host never outranks, or hides, another host's reading.
 */
export function subscriptionLines(groups: HostGroups<RunnerRow>): readonly RailSubscription[] {
  const lines: RailSubscription[] = [];
  const seen = new Set<string>();
  const add = (owner: string, hostName: string | null, paces: readonly SubscriptionPace[]): void => {
    for (const pace of paces) {
      const key = ownerKey(owner, pace.slug);
      if (seen.has(key)) continue;
      seen.add(key);
      lines.push({ ...subscriptionLine(pace), key, hostName });
    }
  };
  for (const { card } of groups.cards) add(`host:${card.hostId}`, card.hostName, card.subscriptionPaces);
  for (const row of groups.hostless) add(`runner:${row.runner_id}`, null, row.subscriptionPaces);
  return lines;
}

const ownerKey = (owner: string, slug: string): string => `${owner}\u0000${slug}`;

/**
 * The subscription lines folded to one per consolidated subscription, placed at its first member's line. An entry of
 * several members draws the hub's own pick of its reading (`bzh:frontend-domain-boundary` — never re-picked here),
 * aged against `nowMs` and naming every member host; a lone member's line stays its own. Either is named with its
 * distinct runner count when more than one runner spends it. A line no consolidated entry claims stays as it is.
 */
export function consolidateLines(
  lines: readonly RailSubscription[],
  consolidated: readonly ConsolidatedSubscription[],
  nowMs: number,
): readonly RailSubscription[] {
  const entryOf = new Map<string, ConsolidatedSubscription>();
  for (const entry of consolidated) {
    for (const member of entry.members) {
      const owner = member.hostId !== null ? `host:${member.hostId}` : member.runnerId !== null ? `runner:${member.runnerId}` : null;
      if (owner !== null) entryOf.set(ownerKey(owner, member.slug), entry);
    }
  }
  const placed = new Set<ConsolidatedSubscription>();
  const out: RailSubscription[] = [];
  for (const line of lines) {
    const entry = entryOf.get(line.key);
    if (entry === undefined) {
      out.push(line);
      continue;
    }
    if (placed.has(entry)) continue;
    placed.add(entry);
    const merged = entry.members.length > 1 ? mergedLine(line, entry, nowMs) : line;
    out.push(entry.runnerCount > 1 ? { ...merged, name: `${line.name} (${entry.runnerCount})` } : merged);
  }
  return out;
}

/** The line standing for a consolidated entry of several members: the entry's own reading, named for every member host. */
function mergedLine(first: RailSubscription, entry: ConsolidatedSubscription, nowMs: number): RailSubscription {
  const [pace] = hubSubscriptionPaces(
    [
      {
        slug: first.slug,
        name: first.name,
        windows: entry.windows,
        sampled_at: entry.sampledAt,
        condition: entry.lapsed ? 'credential_lapsed' : null,
        miss_reason: null,
      },
    ],
    nowMs,
  );
  const hosts = [...new Set(entry.members.flatMap((member) => (member.hostName === null ? [] : [member.hostName])))];
  return { ...subscriptionLine(pace), key: first.key, hostName: hosts.length > 0 ? hosts.join(', ') : null };
}

/** A runner's agents: one gauge, its agents busy of the count it shares across its bindings; none where it declares none. */
export function agentGauges(row: RunnerRow): readonly Gauge[] {
  const declared = declaredAgents([row]);
  return declared === null ? [] : [{ name: 'agents', used: busyAgents([row]), total: declared }];
}

/** The rail's view model: the subscriptions, then the hosted runners in card order and the host-less after, then
 * both grouped by host with each group's env strips. */
export function railVm(
  groups: HostGroups<RunnerRow>,
  consolidated: readonly ConsolidatedSubscription[],
  nowMs: number,
  includeEmptyHosts = false,
): RailVm {
  // The memberships come from the cards the Fleet tab itself resolves against, so a lens-hidden host never reaches a link.
  const memberships = groups.cards.map(({ card, rows }) => ({ host_id: card.hostId, runner_ids: rows.map((row) => row.runner_id) }));
  const hosted = groups.cards.flatMap(({ rows }) => rows.map((row) => ({ row, fleetId: fleetIdOf(row.runner_id, memberships) })));
  const hostless = groups.hostless.map((row) => ({ row, fleetId: fleetIdOf(row.runner_id, memberships) }));
  const rows: readonly RailRow[] = [...hosted, ...hostless].map((entry) => ({ ...entry, light: runnerLight(entry.row), agents: agentGauges(entry.row) }));
  const railGroups: RailGroup[] = groups.cards.map(({ card, rows: cardRows }) => ({
    key: `host:${card.hostId}`,
    label: card.hostName,
    hostId: card.hostId,
    rows: rows.filter((entry) => cardRows.includes(entry.row)),
    envs: envGauges({ cards: [{ card, rows: cardRows }], hostless: [] }),
  }));
  if (groups.hostless.length > 0) {
    railGroups.push({
      key: 'unhosted',
      label: 'unhosted',
      hostId: null,
      rows: rows.filter((entry) => groups.hostless.includes(entry.row)),
      envs: envGauges({ cards: [], hostless: groups.hostless }),
    });
  }
  return {
    subscriptions: consolidateLines(subscriptionLines(groups), consolidated, nowMs),
    rows,
    groups: includeEmptyHosts ? railGroups : railGroups.filter((group) => group.rows.length > 0 || group.envs.length > 0),
  };
}
