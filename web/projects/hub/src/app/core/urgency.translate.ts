import { openLookup, openUnknown, type Urgency, type UrgencyReference } from 'fleet/core';
import type { UrgencyRef, UrgencyRetireRefusal as WireUrgencyRetireRefusal, UrgencyView } from 'fleet/hub-api';

const fromUrgencyRetireRefusal = openLookup<WireUrgencyRetireRefusal, NonNullable<Urgency['retireRefusal']>>({
  is_default: 'is_default', move_refused: 'move_refused', in_use: 'in_use',
}, openUnknown);

export function fromUrgencyRef(wire: UrgencyRef): UrgencyReference {
  return { id: wire.urgency_id, slug: wire.slug };
}

export function fromUrgencyView(wire: UrgencyView): Urgency {
  return {
    id: wire.urgency_id,
    slug: wire.slug,
    name: wire.name,
    color: wire.color,
    emoji: wire.emoji,
    icon: wire.icon === null ? null : { mediaType: wire.icon.media_type, digest: wire.icon.digest },
    retired: wire.retired,
    default: wire.default,
    place: wire.place,
    revision: wire.revision,
    openChunks: wire.open_chunks,
    retireRefusal: wire.retire_refusal === null ? null : fromUrgencyRetireRefusal(wire.retire_refusal),
    createdAt: wire.created_at,
    createdBy: wire.created_by,
  };
}
