import type { Open } from '../open-vocabulary.domain';

/** Metadata for an urgency's image mark; the image bytes are read separately. */
export interface UrgencyIcon {
  readonly mediaType: string;
  readonly digest: string;
}

/** A reference to an urgency, resolved against the tenant's urgency set. */
export interface UrgencyReference {
  readonly id: string;
  readonly slug: string;
}

/** Why the hub refuses a retire by the reading caller that names no destination; `null` on the view when none does. */
export type UrgencyRetireRefusal = Open<'is_default' | 'move_refused' | 'in_use'>;

/** The hub's urgency read facts, including its lifecycle and default judgments. */
export interface Urgency {
  readonly id: string;
  readonly slug: string;
  readonly name: string;
  readonly color: string;
  readonly emoji: string | null;
  readonly icon: UrgencyIcon | null;
  readonly retired: boolean;
  readonly default: boolean;
  readonly place: number | null;
  readonly revision: number;
  readonly openChunks: number;
  readonly retireRefusal: UrgencyRetireRefusal | null;
  readonly createdAt: string;
  readonly createdBy: string;
}
