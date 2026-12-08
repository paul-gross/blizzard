import type { UrgencyReference, Urgency } from 'fleet/core';
import type { UrgencyIconRef } from './urgency-icon.query';

export function resolveUrgency(ref: UrgencyReference | null | undefined, urgencies: readonly Urgency[] | undefined): Urgency | null {
  return ref == null ? null : urgencies?.find((urgency) => urgency.id === ref.id) ?? null;
}

export function urgencyPill(chunk: { urgency: UrgencyReference | null; terminal: boolean }, urgencies: readonly Urgency[] | undefined): Urgency | null {
  const urgency = resolveUrgency(chunk.urgency, urgencies);
  return chunk.terminal || urgency?.default !== false ? null : urgency;
}

/** The ref of the image mark the board shows for an urgency: a nondefault urgency with an icon and no emoji. */
export function urgencyMarkIconRef(urgency: Urgency): UrgencyIconRef | null {
  return urgency.default || urgency.emoji || !urgency.icon ? null : { key: urgency.id, digest: urgency.icon.digest };
}

/** The distinct image marks the chunks' banners show. */
export function bannerUrgencyIcons(chunks: readonly { urgency?: UrgencyReference | null; terminal: boolean }[], urgencies: readonly Urgency[] | undefined): { key: string; digest: string }[] {
  const icons = new Map<string, UrgencyIconRef>();
  for (const chunk of chunks) {
    const urgency = urgencyPill({ urgency: chunk.urgency ?? null, terminal: chunk.terminal }, urgencies);
    const ref = urgency && urgencyMarkIconRef(urgency);
    if (ref) icons.set(ref.key, ref);
  }
  return [...icons.values()];
}

/** The ref an urgency's uploaded icon is read by, `null` when it has none. */
export function urgencyIconRef(urgency: Urgency | undefined): UrgencyIconRef | null {
  return urgency?.icon ? { key: urgency.id, digest: urgency.icon.digest } : null;
}
