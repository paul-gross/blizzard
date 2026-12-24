import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { apply, form } from '@angular/forms/signals';
import { asyncState } from 'fleet/core';
import { createRefusalState, submitForm } from 'fleet/forms';
import { type KitAsyncStateValue, KitButton, KitMasterDetail, KitPanel, KitPanelHeader } from 'fleet/kit';
import { ViewportService } from 'fleet/viewport';

import { hasPermission, injectMeQuery } from '../../core/auth/me.query';
import { ProjectLens, lensLink } from '../../core/project-lens';
import { injectProjectDomainsQuery } from '../../core/projects.query';
import { injectChildRouteParam } from '../../core/route-state';
import { injectProjectRunnersQuery } from '../../core/runners.query';
import { ConfigFieldTreeDialog } from '../config-field-tree-dialog';
import { projectDraft, type ProjectDraft } from './project.domain';
import { PROJECT_FIELDS } from './project-fields';
import { projectCreateSchema } from './project.form';
import { injectProjectService } from './project.service';
import {
  listedProjects,
  projectIdForSlug,
  projectRows,
  servedProjectIds,
} from './projects.model';
import { createdProjectLens, projectToOpen } from './project-open.model';
import { rowIds } from '../../core/row-ids.model';
import { injectProjectFigures } from './projects.query';
import { ProjectsTable } from './projects-table';

/**
 * `/setup/projects` — the tenant's projects beside a `<router-outlet>` holding the project the
 * URL names by id (`project-detail.ts`), list and detail each a panel. It lists every project in the tenant whatever
 * the lens; on desktop the lens only picks which project a bare tab opens — the lensed one, else the first. Each row tells how the project is wired — its linked
 * sources and repositories and its queue — and what it still needs, a runner among them.
 */
@Component({
  selector: 'app-projects-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigFieldTreeDialog, KitButton, KitMasterDetail, KitPanel, KitPanelHeader, ProjectsTable, RouterOutlet],
  templateUrl: './projects-page.html',
  styleUrl: './projects-page.css',
})
export class ProjectsPage {
  private readonly router = inject(Router);
  private readonly viewport = inject(ViewportService);
  private readonly lens = inject(ProjectLens);

  protected readonly mobile = computed(() => this.viewport.mode() === 'mobile');
  private readonly projectsQuery = injectProjectDomainsQuery();
  private readonly runnersQuery = injectProjectRunnersQuery();

  protected readonly selectedKey = injectChildRouteParam('key');
  private readonly lensId = computed(() => projectIdForSlug(this.projectsQuery.data(), this.lens.slug()));
  private readonly listed = computed(() => listedProjects(this.projectsQuery.data()));
  private readonly figures = injectProjectFigures(() => this.listed());
  private readonly servedIds = computed(() =>
    servedProjectIds(this.projectsQuery.data() ?? [], this.runnersQuery.data()),
  );
  protected readonly rows = computed(() =>
    projectRows(this.listed(), this.figures(), this.servedIds()),
  );
  protected readonly state = computed<KitAsyncStateValue>(() =>
    asyncState(this.projectsQuery, this.rows().length === 0),
  );

  private readonly meQuery = injectMeQuery();
  private readonly projectService = injectProjectService();
  protected readonly fields = PROJECT_FIELDS;
  private readonly createRefusal = createRefusalState<ProjectDraft>();
  protected readonly createForm = form(signal(projectDraft(null)), (p) => {
    apply(p, projectCreateSchema);
    apply(p, this.createRefusal.schema);
  });
  protected readonly createOpen = signal(false);

  /** New is a write: a desktop with `project:edit` only. */
  protected readonly canCreate = computed(() => !this.mobile() && hasPermission(this.meQuery.data(), 'project:edit'));

  constructor() {
    // On desktop a bare Projects tab opens a project rather than an empty detail; a phone stays on the list.
    effect(() => {
      const open = projectToOpen({
        selected: this.selectedKey(),
        lensId: this.lensId(),
        rows: rowIds(this.rows(), 'key'),
        settled: !this.projectsQuery.isPending() && !this.projectsQuery.isError(),
        mobile: this.mobile(),
      });
      if (open !== null) {
        void this.router.navigate(this.lens.link(['/setup', 'projects', open]), { replaceUrl: true });
      }
    });
  }

  protected onPick(key: string): void {
    void this.router.navigate(this.lens.link(['/setup', 'projects', key]));
  }

  protected onBack(): void {
    void this.router.navigate(this.lens.link(['/setup', 'projects']));
  }

  protected onNew(): void {
    this.createRefusal.clear();
    this.createForm().reset(projectDraft(null));
    this.createOpen.set(true);
  }

  protected async onCreate(): Promise<void> {
    await submitForm(this.createForm, (draft) =>
      this.projectService.create(draft, (project) => {
        this.createOpen.set(false);
        const commands = lensLink(['/setup', 'projects', project.project_id], createdProjectLens(this.lens.lensed(), project.slug));
        void this.router.navigate(commands);
      }),
      { refusalState: this.createRefusal },
    );
  }
}
