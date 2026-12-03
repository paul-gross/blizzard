import { computed, type Signal } from '@angular/core';
import { confirmGoneFindingsMutationKey, notAFindingFindingsMutationKey, reopenFindingsMutationKey, resolveFindingsMutationKey, supersedeFindingsMutationKey, wontFixFindingsMutationKey } from '../../core/mutation-keys';
import { injectHubFindingClassesQuery, injectHubFindingsBucketQuery } from '../core/finding.query';
import { injectHubRoutinesQuery } from '../core/routines.query';
import { injectHubScopesQuery } from '../core/scopes.query';
import { injectPendingMutationVariables } from 'fleet/core';
import { injectProjectFilter } from '../../core/project-filter';
import { type GardenRecordRef, ownerOf, parseRecordKey, recordKey, recordRef } from '../core/garden-record';
import type { GardenProjectSelection } from '../core/project-selection';
import { type KitChipOption } from 'fleet/kit/chips';
import { type KitSelectOption } from 'fleet/kit/select';
import { injectProjectMarkerOf, type ProjectMarkerOf } from '../core/project-marker';
import { FINDING_STATES, type Finding, type FindingState } from '../core/finding.domain';
import type { Routine } from '../core/routine.domain';
import type { Scope } from '../core/scope.domain';
import { type FindingExitVars } from '../core/finding.mutations';

import { injectQueryFilters } from '../../core/route-state';

const ALL_CLASSES = 'all';
const ALL_STATES = 'all';
/** UI-only chip sentinels for the "every routine"/"every scope" chip — never sent to
 * the server and never stored in the URL, where `null` is what actually rides both
 * the URL and the API call. Routine names and scope slugs are operator-authored,
 * exactly like `class` below, so they carry the same collision-guarding prefix. */
const ALL_ROUTINES = 'all';
const ALL_SCOPES = 'all';

/** `class` is opaque, deployment-chosen vocabulary — this prefix keeps a real class
 * literally named `all` from colliding with {@link ALL_CLASSES}. */
const CLASS_VALUE_PREFIX = 'class:';
/** Routine names are operator-authored, exactly like `class` above — this prefix
 * keeps a real routine literally named `all` from colliding with {@link ALL_ROUTINES}. */
const ROUTINE_VALUE_PREFIX = 'routine:';
/** Scope slugs are operator-authored, exactly like `class` above — this prefix
 * keeps a real scope literally named `all` from colliding with {@link ALL_SCOPES}. */
const SCOPE_VALUE_PREFIX = 'scope:';

/** The swatch fields of a filter option for a record of `projectId` — none where project colours are not shown. */
function swatchOf(
  markerOf: ProjectMarkerOf,
  projectId: string | null,
): Pick<KitSelectOption, 'swatchColor' | 'swatchLabel'> {
  const marker = markerOf(projectId);
  return marker === null ? {} : { swatchColor: marker.color, swatchLabel: marker.name };
}

export interface FindingsBucketFilters {
  /** The loaded routines — what a finding's routine slug resolves against for its display name. */
  readonly routines: Signal<readonly Routine[]>;
  readonly selectedRoutine: Signal<string | null>;
  readonly selectedScope: Signal<string | null>;
  readonly routineChips: Signal<readonly KitSelectOption[]>;
  readonly routineChipValue: Signal<string>;
  readonly scopeChips: Signal<readonly KitSelectOption[]>;
  readonly scopeChipValue: Signal<string>;
  onRoutineChoose(routine: string): void;
  onScopeChoose(scope: string): void;
  readonly classChips: Signal<readonly KitChipOption[]>;
  readonly classChipValue: Signal<string>;
  onClassChoose(value: string): void;
  readonly stateChips: readonly KitChipOption[];
  readonly stateFilter: Signal<string>;
  onStateChoose(value: string): void;
  readonly bucketQuery: ReturnType<typeof injectHubFindingsBucketQuery>;
  readonly bucketRows: Signal<readonly Finding[]>;
  readonly filteredBucket: Signal<readonly Finding[]>;
}

/**
 * The findings triage bucket's routine/scope pair, class/state filters, and the
 * bucket read itself.
 *
 * All four filters live in the URL's query string (`route-state.ts`), not in
 * signals of their own: a filtered bucket is then a link the operator can send
 * somebody, and it survives every navigation this tab makes.
 *
 * The bucket's resting state, with no query params at all, is "every routine, every
 * scope" — `null`/`null`. {@link selectedRoutine}/{@link selectedScope} read the URL
 * straight through with no fallback: `null` is itself a meaningful "all" state.
 * Routine and scope render as {@link KitChipOption} rows, `classChips`/`stateChips`'s
 * own shape, each carrying a leading "All" chip
 * ({@link routineChipValue}/{@link scopeChipValue} map the `null` filter state onto
 * it, `classChipValue`'s own pattern).
 */
export function injectFindingsBucketFilters(): FindingsBucketFilters {
  const url = injectQueryFilters();
  const lens = injectProjectFilter();
  const routinesQuery = injectHubRoutinesQuery();
  const scopesQuery = injectHubScopesQuery();
  const markerOf = injectProjectMarkerOf();
  const routines = computed<readonly Routine[]>(() => routinesQuery.data() ?? []);
  const scopes = computed<readonly Scope[]>(() => scopesQuery.data() ?? []);

  const selectedRoutine = computed<string | null>(() => url.read('routine'));
  const selectedScope = computed<string | null>(() => url.read('scope'));

  /** A record's reference as a filter value carries it: qualified by its project on All, bare under a lens. */
  const valueRef = (owner: Parameters<typeof recordRef>[0], slug: string): GardenRecordRef =>
    lens() === null ? recordRef(owner, slug) : { project: null, slug };
  const routineRef = computed(() => parseRecordKey(selectedRoutine()));
  const scopeRef = computed(() => parseRecordKey(selectedScope()));

  /** The project a chosen routine or scope belongs to — the project the other list, and the reads, narrow to. `null`
   * with neither chosen, or under a lens. */
  const chosenProject = computed<string | null>(() => routineRef()?.project ?? scopeRef()?.project ?? null);
  const selection = (): GardenProjectSelection => {
    const project = chosenProject();
    return project === null ? 'lens' : { project };
  };

  /** Once a scope is chosen, only its project's routines are listed, and the other way round, so the two never
   * disagree. */
  const routinesOffered = computed(() => {
    const project = scopeRef()?.project ?? null;
    return project === null ? routines() : routines().filter((r) => ownerOf(r) === project);
  });
  const scopesOffered = computed(() => {
    const project = routineRef()?.project ?? null;
    return project === null ? scopes() : scopes().filter((s) => ownerOf(s) === project);
  });

  const routineChips = computed<readonly KitSelectOption[]>(() => [
    { value: ALL_ROUTINES, label: 'All routines', testid: 'gardening-findings-routine-all' },
    ...routinesOffered().map((r) => ({
      value: ROUTINE_VALUE_PREFIX + recordKey(valueRef(r, r.slug)),
      label: r.name,
      testid: `gardening-findings-routine-item-${recordKey(valueRef(r, r.slug))}`,
      ...swatchOf(markerOf(), r.projectId),
    })),
  ]);
  const routineChipValue = computed<string>(() => {
    const r = selectedRoutine();
    return r === null ? ALL_ROUTINES : ROUTINE_VALUE_PREFIX + r;
  });
  const scopeChips = computed<readonly KitSelectOption[]>(() => [
    { value: ALL_SCOPES, label: 'All scopes', testid: 'gardening-findings-scope-all' },
    ...scopesOffered().map((s) => ({
      value: SCOPE_VALUE_PREFIX + recordKey(valueRef(s, s.slug)),
      label: s.slug,
      testid: `gardening-findings-scope-item-${recordKey(valueRef(s, s.slug))}`,
      ...swatchOf(markerOf(), s.projectId),
    })),
  ]);
  const scopeChipValue = computed<string>(() => {
    const s = selectedScope();
    return s === null ? ALL_SCOPES : SCOPE_VALUE_PREFIX + s;
  });

  /** Each pick patches only its own URL param. It also clears the class/state
   * filters, so a filter chosen against the old bucket can't strand the new one
   * looking empty with no active chip explaining why. */
  function onRoutineChoose(value: string): void {
    url.patch({
      routine: value === ALL_ROUTINES ? null : value.slice(ROUTINE_VALUE_PREFIX.length),
      class: null,
      state: null,
    });
  }
  function onScopeChoose(value: string): void {
    url.patch({
      scope: value === ALL_SCOPES ? null : value.slice(SCOPE_VALUE_PREFIX.length),
      class: null,
      state: null,
    });
  }

  const classFilter = computed<string | null>(() => url.read('class'));
  const stateFilter = computed<string>(() => url.read('state') ?? 'live');
  const routineSlug = computed<string | null>(() => routineRef()?.slug ?? null);
  const scopeSlug = computed<string | null>(() => scopeRef()?.slug ?? null);
  const bucketQuery = injectHubFindingsBucketQuery(
    routineSlug,
    scopeSlug,
    classFilter,
    () => (stateFilter() === ALL_STATES ? null : stateFilter()),
    selection,
  );
  const classesQuery = injectHubFindingClassesQuery(routineSlug, scopeSlug, selection);
  const bucketRows = computed<readonly Finding[]>(() => bucketQuery.data()?.pages.flatMap((page) => page.findings) ?? []);

  /** Every finding id any of the six human-driven triage verbs is currently pending
   * for (`bzh:frontend-pending-override`), paired with that verb's own known
   * resulting state — the exit five (`resolve`, `confirm-gone`, `wont-fix`,
   * `not-a-finding`, `supersede`) and `reopen`. Each fires the bulk
   * `FindingExitVars.findingIds` shape (`FindingSupersedeVars` too, which only adds a
   * field this read never touches), read by `mutationKey` alone
   * (`injectPendingMutationVariables`) rather than by owning any of the six mutations
   * here — the triage dialog that actually fires them (through
   * `triage/finding-triage.service.ts`) is a sibling surface this list never mounts.
   *
   * Each of these six verbs' resulting finding state is fixed and known ahead
   * of the call settling (`reopened` resolves to `"live"`).
   * {@link filteredBucket} decides which of these are hideable against the active
   * {@link stateFilter}. */
  const resolvePending = injectPendingMutationVariables<FindingExitVars>(resolveFindingsMutationKey);
  const confirmGonePending = injectPendingMutationVariables<FindingExitVars>(confirmGoneFindingsMutationKey);
  const wontFixPending = injectPendingMutationVariables<FindingExitVars>(wontFixFindingsMutationKey);
  const notAFindingPending = injectPendingMutationVariables<FindingExitVars>(notAFindingFindingsMutationKey);
  const supersedePending = injectPendingMutationVariables<FindingExitVars>(supersedeFindingsMutationKey);
  const reopenPending = injectPendingMutationVariables<FindingExitVars>(reopenFindingsMutationKey);

  /** Each pending list above paired with the fixed state its own verb resolves to;
   * pinned by `gardening-findings-page.spec.ts`'s "keeps the row visible on a
   * same-state re-dispatch — …". */
  const pendingByResultingState = computed<readonly { readonly findingIds: readonly string[]; readonly resultingState: FindingState }[]>(
    () => [
      { findingIds: resolvePending().flatMap((v) => v.findingIds), resultingState: 'resolved' },
      { findingIds: confirmGonePending().flatMap((v) => v.findingIds), resultingState: 'gone-confirmed' },
      { findingIds: wontFixPending().flatMap((v) => v.findingIds), resultingState: 'wont-fix' },
      { findingIds: notAFindingPending().flatMap((v) => v.findingIds), resultingState: 'not-a-finding' },
      { findingIds: supersedePending().flatMap((v) => v.findingIds), resultingState: 'superseded' },
      { findingIds: reopenPending().flatMap((v) => v.findingIds), resultingState: 'live' },
    ],
  );

  const classChips = computed<readonly KitChipOption[]>(() => {
    const classes = classesQuery.data() ?? [];
    return [
      { value: ALL_CLASSES, label: 'All classes', testid: 'gardening-finding-class-all' },
      ...classes.map((c) => ({ value: CLASS_VALUE_PREFIX + c, label: c, testid: `gardening-finding-class-item-${c}` })),
    ];
  });
  const classChipValue = computed<string>(() => {
    const cls = classFilter();
    return cls === null ? ALL_CLASSES : CLASS_VALUE_PREFIX + cls;
  });
  function onClassChoose(value: string): void {
    url.patch({ class: value === ALL_CLASSES ? null : value.slice(CLASS_VALUE_PREFIX.length) });
  }

  /** The finding state vocabulary is fixed, unlike `class`, so these
   * carry no value prefix and no collision guard. */
  const stateChips: readonly KitChipOption[] = [
    { value: ALL_STATES, label: 'All states', testid: 'gardening-finding-state-all' },
    ...FINDING_STATES.map((s) => ({ value: s, label: s, testid: `gardening-finding-state-item-${s}` })),
  ];
  function onStateChoose(value: string): void {
    url.patch({ state: value });
  }

  /** Under a concrete state chip, hide pending rows whose verb resolves to another state
   * (`bzh:frontend-pending-override`). No cache write backs this — a rejected call
   * reverts the dropped row the instant its mutation's `isPending()` clears. Pinned by
   * `gardening-findings-page.spec.ts`'s "keeps the row visible on a same-state
   * re-dispatch — …" and "does not drop the row under 'All states'…". */
  const filteredBucket = computed<readonly Finding[]>(() => {
    const st = stateFilter();
    const hideable =
      st === ALL_STATES
        ? new Set<string>()
        : new Set(
            pendingByResultingState()
              .filter((entry) => entry.resultingState !== st)
              .flatMap((entry) => entry.findingIds),
          );
    return bucketRows().filter((f) => !hideable.has(f.id));
  });

  return {
    routines,
    selectedRoutine,
    selectedScope,
    routineChips,
    routineChipValue,
    scopeChips,
    scopeChipValue,
    onRoutineChoose,
    onScopeChoose,
    classChips,
    classChipValue,
    onClassChoose,
    stateChips,
    stateFilter,
    onStateChoose,
    bucketQuery,
    bucketRows,
    filteredBucket,
  };
}
