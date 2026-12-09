import { computed, inject, type Signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute } from '@angular/router';
import { map } from 'rxjs';

import { ProjectLens } from '../../core/project-lens';
import { injectChildRouteParam } from '../../core/route-state';
import { type GardenRecordRef, recordKey } from './garden-record.domain';

/** The route param naming a record's project in `/gardening/{tab}/{recordProject}/{slug}`, the route a named record
 * has on All. Under a lens the project is the lens's, and the route carries the slug alone. */
export const RECORD_PROJECT_PARAM = 'recordProject';

/** Whether the board is on All, where a named record is addressed by its project plus its slug. */
export function injectRecordsQualified(): Signal<boolean> {
  const lens = inject(ProjectLens);
  return computed(() => lens.slug() === null);
}

function routedRef(project: string | null, slug: string | null): GardenRecordRef | null {
  return slug === null ? null : { project, slug };
}

/** The record the active detail child of a list route names, from its `slugParam` and project params; `null` on the bare child. */
export function injectChildRecordRef(slugParam: string): Signal<GardenRecordRef | null> {
  const slug = injectChildRouteParam(slugParam);
  const project = injectChildRouteParam(RECORD_PROJECT_PARAM);
  return computed(() => routedRef(project(), slug()));
}

/** The row key of the record the active detail child of a list route names — its slug under a lens, its project plus
 * slug on All; `null` on the bare child. */
export function injectChildRecordKey(slugParam: string): Signal<string | null> {
  const ref = injectChildRecordRef(slugParam);
  return computed(() => {
    const routed = ref();
    return routed === null ? null : recordKey(routed);
  });
}

/** The record this detail route names, from its `slugParam` and project params; `null` on the bare child. */
export function injectOwnRecordRef(slugParam: string): Signal<GardenRecordRef | null> {
  const route = inject(ActivatedRoute);
  return toSignal(
    route.paramMap.pipe(map((params) => routedRef(params.get(RECORD_PROJECT_PARAM), params.get(slugParam)))),
    { initialValue: null },
  );
}
