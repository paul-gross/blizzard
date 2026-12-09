import { type GardenRecordRef, recordRef, sameRecord } from './garden-record.domain';
import type { Routine } from './routine.domain';

/** The display `name` of the loaded routine `ref` names — its slug inside its own project — or the slug itself while
 * the routine is not loaded, so a row naming a routine always reads as something. */
export function routineDisplayName(ref: GardenRecordRef, routines: readonly Routine[] | undefined): string {
  return routines?.find((r) => sameRecord(recordRef(r, r.slug), ref))?.name ?? ref.slug;
}
