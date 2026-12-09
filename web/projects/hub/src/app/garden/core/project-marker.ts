import { type Signal, computed } from '@angular/core';
import type { KitSelectOption } from 'fleet/kit/select';

import { injectProjectDomainsQuery } from '../../core/projects.query';
import { injectShowProjectColors, projectColorMap } from '../../core/project-lens-colors';

/** How a garden record shows its project: the project's colour, and its name — the swatch's tooltip and accessible name. */
export interface ProjectMarker {
  readonly color: string;
  readonly name: string;
}

/** The marker of the project `projectId` names; `null` where project colours are not shown or the project is unknown. */
export type ProjectMarkerOf = (projectId: string | null | undefined) => ProjectMarker | null;

/** A {@link ProjectMarkerOf} over `projects`, gated by `shown` (`injectShowProjectColors`): no marker under a lens or on
 * a one-project tenant. */
export function projectMarkers(
  shown: boolean,
  projects: readonly { readonly project_id: string; readonly name: string; readonly color: string }[] | undefined,
): ProjectMarkerOf {
  const colors = projectColorMap(shown, projects);
  return (projectId) => {
    const color = projectId ? colors?.get(projectId) : undefined;
    const name = projectId ? projects?.find((project) => project.project_id === projectId)?.name : undefined;
    return color && name ? { color, name } : null;
  };
}

/** The garden's project markers, read in an injection context: a record's project as a swatch colour and name on All with
 * several projects, none otherwise. Tenant-wide pieces (the graph library, urgencies, work items) never ask. */
export function injectProjectMarkerOf(): Signal<ProjectMarkerOf> {
  const shown = injectShowProjectColors();
  const projects = injectProjectDomainsQuery();
  return computed(() => projectMarkers(shown(), projects.data()));
}

/** The swatch fields of a filter option for a record of `projectId` — none where project colours are not shown. */
export function swatchOf(
  markerOf: ProjectMarkerOf,
  projectId: string | null,
): Pick<KitSelectOption, 'swatchColor' | 'swatchLabel'> {
  const marker = markerOf(projectId);
  return marker === null ? {} : { swatchColor: marker.color, swatchLabel: marker.name };
}
