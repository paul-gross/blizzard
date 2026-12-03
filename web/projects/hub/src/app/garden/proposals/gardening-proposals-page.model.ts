import { type KitChipOption } from 'fleet/kit/chips';
import { type KitSelectOption } from 'fleet/kit/select';
import { type GardenRecordRef, ownerOf, recordKey, recordRef } from '../core/garden-record';
import type { Proposal } from '../core/proposal.domain';
import type { Routine } from '../core/routine.domain';
import { routineDisplayName } from '../core/routine-display-name';
import { type GardenProposalAcceptVars, type GardenProposalPassVars } from './garden-proposal.mutations';
import type { ProjectMarkerOf } from '../core/project-marker';
import { type ProposalListRowVm } from './proposal-list';

/** A proposal is still waiting on a person exactly when it carries no closure. */
export function isGardenProposalWaiting(proposal: Proposal): boolean {
  return proposal.closure == null;
}

/** The class chip row's "All classes" value. */
export const ALL_CLASSES = 'all';

/** Every real class chip's value carries this prefix, so it can never collide with
 * {@link ALL_CLASSES} no matter what a deployment names a class (`class` is opaque,
 * deployment-chosen vocabulary) — a class literally named `all` is a
 * real possibility, not a contrived one, and `KitChips` tracks and selects by
 * `value` alone. The class chip's `testid` carries its own `-item-` guard against the
 * same collision, one prefix protecting each of the two identifiers `KitChips` reads
 * off an option. */
export const CLASS_VALUE_PREFIX = 'class:';

/** The docket's waiting filter as it rides the URL: absent is the default (only
 * proposals not yet closed), and this one value widens it to every proposal. */
export const SHOW_ALL = 'all';

/** The routine chip row's "All routines" value. */
export const ALL_ROUTINES = 'all';

/** The `class` URL param a class chip's `value` names — `null` for {@link ALL_CLASSES}, which drops it. */
export function classParam(value: string): string | null {
  return value === ALL_CLASSES ? null : value.slice(CLASS_VALUE_PREFIX.length);
}

/** The `routine` URL param a routine chip's `value` names — `null` for {@link ALL_ROUTINES}, which drops it. */
export function routineParam(value: string): string | null {
  return value === ALL_ROUTINES ? null : value;
}

/** The `show` URL param a waiting chip's `value` names — `null`, the waiting-only default, for any but {@link SHOW_ALL}. */
export function showParam(value: string): string | null {
  return value === SHOW_ALL ? SHOW_ALL : null;
}

/** The docket's three filters plus the proposals a Pass/Accept is in flight for. */
export interface ProposalFilters {
  readonly waitingOnly: boolean;
  /** `null` means every class. */
  readonly cls: string | null;
  /** `null` means every routine; a reference without a project (a lensed link) matches by slug alone. */
  readonly routine: GardenRecordRef | null;
  readonly closing: ReadonlySet<string>;
}

/** Every proposal id a Pass or Accept mutation is currently pending for
 * (`bzh:frontend-pending-override`) — closure is terminal whichever kind lands, so
 * only the id matters. */
export function pendingClosureIds(
  passes: readonly GardenProposalPassVars[],
  accepts: readonly GardenProposalAcceptVars[],
): ReadonlySet<string> {
  return new Set([...passes, ...accepts].map((v) => v.proposalId));
}

/** Every class present in the fetched data, alphabetized, each with an "All
 * classes" chip ahead of them — never a hardcoded vocabulary. */
export function proposalClassChips(proposals: readonly Proposal[]): readonly KitChipOption[] {
  const classes = Array.from(new Set(proposals.map((p) => p.proposalClass))).sort((a, b) => a.localeCompare(b));
  return [
    { value: ALL_CLASSES, label: 'All classes', testid: 'gardening-proposal-class-all' },
    ...classes.map((c) => ({
      value: CLASS_VALUE_PREFIX + c,
      label: c,
      testid: `gardening-proposal-class-item-${c}`,
    })),
  ];
}

/** The class chip value naming `cls`, or the "All classes" chip for `null`. */
export function classChipValue(cls: string | null): string {
  return cls === null ? ALL_CLASSES : CLASS_VALUE_PREFIX + cls;
}

/** Every routine present in the fetched data, keyed by project and slug and labelled by display name, alphabetized,
 * each with an "All routines" chip ahead of them — never a hardcoded vocabulary, mirroring
 * {@link proposalClassChips}. Two projects' same-slug routines are two chips; `qualified` carries each chip's project
 * (on All), else a chip is the bare slug (under a lens, where the lens is the project). A routine-less
 * operator-authored proposal contributes no chip of its own: `null` names no routine to filter by. Each chip carries
 * its project's swatch where `markerOf` marks it. */
export function proposalRoutineChips(
  proposals: readonly Proposal[],
  routines: readonly Routine[] | undefined,
  qualified = false,
  markerOf: ProjectMarkerOf = () => null,
): readonly KitSelectOption[] {
  const refs = new Map<string, { readonly ref: GardenRecordRef; readonly projectId: string | null }>();
  for (const p of proposals) {
    if (p.routineSlug !== null)
      refs.set(recordKey(recordRef(p, p.routineSlug)), { ref: recordRef(p, p.routineSlug), projectId: p.projectId });
  }
  const chips = [...refs.values()]
    .map(({ ref, projectId }) => ({ ref, projectId, label: routineDisplayName(ref, routines) }))
    .sort((a, b) => a.label.localeCompare(b.label));
  return [
    { value: ALL_ROUTINES, label: 'All routines', testid: 'gardening-proposal-routine-all' },
    ...chips.map(({ ref, projectId, label }) => {
      const marker = markerOf(projectId);
      return {
        value: qualified ? recordKey(ref) : ref.slug,
        label,
        testid: `gardening-proposal-routine-item-${qualified ? recordKey(ref) : ref.slug}`,
        ...(marker === null ? {} : { swatchColor: marker.color, swatchLabel: marker.name }),
      };
    }),
  ];
}

/** The waiting chip value for the current waiting filter. */
export function waitingChipValue(waitingOnly: boolean): string {
  return waitingOnly ? 'waiting' : SHOW_ALL;
}

/** The filtered set every other docket view model derives from: a passed proposal
 * leaves the waiting set and stays reachable under `all`. Under `waitingOnly`, a
 * proposal with a pending Pass/Accept drops out too (`bzh:frontend-pending-override`)
 * — purely computed off the mutations' own variables, never a cache write, so a
 * rejected call reverts the row for free the instant its `isPending()` clears. Only
 * matters in this branch: under `all` the proposal stays visible regardless of its
 * closure, pending or not. */
export function filterProposals(
  proposals: readonly Proposal[],
  filters: ProposalFilters,
): readonly Proposal[] {
  const { waitingOnly, cls, routine, closing } = filters;
  return proposals.filter(
    (p) =>
      (!waitingOnly || (isGardenProposalWaiting(p) && !closing.has(p.id))) &&
      (cls === null || p.proposalClass === cls) &&
      (routine === null || (p.routineSlug === routine.slug && (routine.project === null || ownerOf(p) === routine.project))),
  );
}

/** One docket row per proposal. */
export function proposalListRows(proposals: readonly Proposal[], markerOf: ProjectMarkerOf): readonly ProposalListRowVm[] {
  return proposals.map((p) => ({
    proposalId: p.id,
    title: p.title,
    proposalClass: p.proposalClass,
    waiting: isGardenProposalWaiting(p),
    createdAt: p.createdAt,
    project: markerOf(p.projectId),
  }));
}

/**
 * Where the URL should move so it agrees with the filtered docket, or `null` to stay. A
 * `proposalId` of `null` is the bare docket. A routed proposal the filters keep stays. On desktop, an excluded
 * proposal — or a bare route on a docket that has rows — resolves to the first row; on mobile, an excluded
 * proposal returns to the docket and a bare route stays there. Nothing moves until the list read has `settled`:
 * a pending read reads empty, and a failed one is not evidence the proposal was filtered out. A routed proposal
 * `held` open by a closing dialog stays whatever the filters say.
 */
export function proposalSelectionTarget(
  settled: boolean,
  routed: string | null,
  rowIds: readonly string[],
  mobile: boolean,
  held: string | null = null,
): { readonly proposalId: string | null } | null {
  if (!settled) return null;
  if (routed !== null && (routed === held || rowIds.includes(routed))) return null;
  if (mobile) return routed === null ? null : { proposalId: null };
  const first = rowIds[0] ?? null;
  return routed === null && first === null ? null : { proposalId: first };
}

/** The route a reconciled selection navigates to — the bare docket for `null`, else that proposal's detail. */
export function proposalRoute(proposalId: string | null): readonly string[] {
  return proposalId === null ? ['/gardening', 'proposals'] : ['/gardening', 'proposals', proposalId];
}
