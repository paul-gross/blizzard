import { inject } from '@angular/core';
import { type CanActivateFn, RedirectCommand, Router } from '@angular/router';
import { QueryClient } from '@tanstack/angular-query-experimental';

import { ProjectLens, lensSegmentOf, unlensedUrl } from '../core/project-lens';
import type { Project } from '../core/project.domain';
import { ensureProjectDomains } from '../core/projects.query';

/** The tab and the record a gardening URL on All names: `/gardening/{tab}/{record}`, either part `null` when absent. */
export function gardenPathOf(url: string): { readonly tab: string | null; readonly record: string | null } {
  const segments = unlensedUrl(url).split(/[?#]/, 1)[0].split('/').filter((segment) => segment !== '');
  const [, tab, record] = segments;
  return { tab: tab ?? null, record: record === undefined ? null : decodeURIComponent(record) };
}

/** The tenant's projects, once the shell has entered its tenant; a failed read counts as none. */
async function tenantProjects(): Promise<readonly Project[]> {
  const lens = inject(ProjectLens);
  const queryClient = inject(QueryClient);
  await lens.whenReady();
  return ensureProjectDomains(queryClient).catch((): readonly Project[] => []);
}

/** The query and fragment of `url`, `''` when it has neither. */
function tailOf(url: string): string {
  const end = url.search(/[?#]/);
  return end < 0 ? '' : url.slice(end);
}

/** `url` with `project` inserted ahead of its last path segment: `/gardening/scopes/web` to `/gardening/scopes/{project}/web`. */
function qualifiedUrl(url: string, project: string): string {
  const end = url.search(/[?#]/);
  const path = end < 0 ? url : url.slice(0, end);
  const tail = tailOf(url);
  const last = path.lastIndexOf('/');
  return `${path.slice(0, last)}/${encodeURIComponent(project)}${path.slice(last)}${tail}`;
}

/**
 * The guard of an unqualified named-record link (`/gardening/{tab}/{slug}`) on All, where a slug names a record only
 * inside its project (`blizzard-context:/domain/projects.md` §A call that needs a project).
 *
 * - With exactly one project, the slug can only be that project's: the link opens qualified by it.
 * - With several, the board never guesses: the link opens the tab's list, unselected, with a notice to choose.
 *
 * Under a lens the slug is the project's own, and the link opens as it is.
 */
export const namedRecordGuard: CanActivateFn = async (_route, state) => {
  if (lensSegmentOf(state.url) !== null) return true;
  const router = inject(Router);
  const lens = inject(ProjectLens);
  const projects = await tenantProjects();
  if (projects.length === 1) {
    return new RedirectCommand(router.parseUrl(qualifiedUrl(state.url, projects[0].slug)), { replaceUrl: true });
  }
  const { tab, record } = gardenPathOf(state.url);
  if (tab === null || record === null) return true;
  lens.notify(`A name is unique only inside its project, and this tenant holds several: choose the project to open “${record}” in.`);
  return new RedirectCommand(router.parseUrl(`/gardening/${tab}${tailOf(state.url)}`), { replaceUrl: true });
};
