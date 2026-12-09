import { type Cadence } from '../core/cadence.domain';
import { rowKeyOf } from '../core/garden-record.domain';
import { openWord } from 'fleet/core';
import type { CadenceRowVm } from './cadence-list';
import type { ProjectMarkerOf } from '../core/project-marker';

/** The effective selection: the routed row key while it still names a loaded cadence, else `null`. */
export function presentCadenceKey(key: string | null, cadences: readonly Cadence[], qualified: boolean): string | null {
  if (key === null) return null;
  return cadences.some((c) => rowKeyOf(c, qualified) === key) ? key : null;
}

/** A spacing's minutes in the largest whole unit: `10 days`, `6 hours`, `90 minutes`. */
export function spacingText(minutes: number): string {
  const [n, unit] =
    minutes % 1440 === 0 ? [minutes / 1440, 'day'] : minutes % 60 === 0 ? [minutes / 60, 'hour'] : [minutes, 'minute'];
  return `${n} ${unit}${n === 1 ? '' : 's'}`;
}

/**
 * A cadence's rhythm as one line: its schedule's cron and zone, then its spacing — `0 20 * * * America/Chicago, at
 * least 10 days apart`. A spacing counted from other than its start names its anchor,
 * an anchor this build does not know included, raw.
 */
export function rhythmText(cadence: Pick<Cadence, 'schedule' | 'spacingMinutes' | 'anchor'>): string {
  const parts: string[] = [];
  if (cadence.schedule !== null) parts.push(`${cadence.schedule.cron} ${cadence.schedule.zone}`);
  if (cadence.spacingMinutes !== null) {
    const anchored =
      cadence.anchor === null || cadence.anchor === 'started' ? '' : ` from ${openWord(cadence.anchor)}`;
    parts.push(`at least ${spacingText(cadence.spacingMinutes)} apart${anchored}`);
  }
  return parts.length === 0 ? 'no rhythm' : parts.join(', ');
}

/** The cadence list's rows: each cadence's id, slug, name, lifecycle, and attention. */
export function cadenceRows(
  cadences: readonly Cadence[],
  qualified: boolean,
  markerOf: ProjectMarkerOf,
): readonly CadenceRowVm[] {
  return cadences.map((c) => ({
    key: rowKeyOf(c, qualified),
    id: c.id,
    slug: c.slug,
    name: c.name,
    retired: c.retired,
    attentionCount: c.attention.length,
    project: markerOf(c.projectId),
  }));
}
