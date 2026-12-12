import { changesTotal } from '../core/config-history/config-history.model';
import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { AppLink } from 'fleet/shell';
import { KitTab, KitTabStrip } from 'fleet/kit';

import { SETUP_SECTIONS, type SetupSectionKey } from '../core/sections.model';
import { injectDomainUrgenciesQuery } from '../core/urgencies.query';
import { injectProjectDomainsQuery } from '../core/projects.query';
import { tabCount } from '../core/tab-count';
import { linkedTabCount, liveUrgencyCount } from './setup-shell.model';
import { injectConfigChangesQuery } from './changes/changes.query';
import { injectCredentialsQuery } from './credentials/credentials.query';
import { injectForgeListQuery } from './forges/forges.query';
import { injectLensLinks } from './projects/lens-links';
import { injectRepositoryListQuery } from './repositories/repositories.query';
import { injectSecretsQuery } from './secrets/secrets.query';
import { injectWorkSourcesQuery } from './work-sources/work-sources.query';
import { workSourceKey } from './work-sources/work-sources.model';

/**
 * The Setup group's tab row over its child routes, one tab per {@link SETUP_SECTIONS} entry so each is a deep link. Each
 * tab counts what it holds once its read answers; under a project lens, Work sources and Repositories count what that
 * project links. Changes counts every change the lens selects — the change log's own `total`, read off its first page
 * (the cache entry the Changes tab reads).
 */
@Component({
  selector: 'app-setup-shell',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [AppLink, KitTab, KitTabStrip, RouterLink, RouterLinkActive, RouterOutlet],
  templateUrl: './setup-shell.html',
  styleUrl: './setup-shell.css',
})
export class SetupShell {
  private readonly projectsQuery = injectProjectDomainsQuery();
  private readonly urgenciesQuery = injectDomainUrgenciesQuery();
  private readonly sourcesQuery = injectWorkSourcesQuery(() => false);
  private readonly repositoriesQuery = injectRepositoryListQuery(() => false);
  private readonly forgesQuery = injectForgeListQuery(() => false);
  private readonly credentialsQuery = injectCredentialsQuery(() => false);
  private readonly secretsQuery = injectSecretsQuery(() => false);
  private readonly sourceLinks = injectLensLinks('source');
  private readonly repositoryLinks = injectLensLinks('repository');
  private readonly changesQuery = injectConfigChangesQuery();

  protected readonly sections = SETUP_SECTIONS;

  /** Each tab's count, keyed by its section key; `null` while the read has not answered. */
  protected readonly counts = computed<Readonly<Record<SetupSectionKey, number | null>>>(() => ({
    projects: tabCount(this.projectsQuery.data()),
    urgencies: liveUrgencyCount(this.urgenciesQuery.data()),
    'work-sources': linkedTabCount(this.sourcesQuery.data(), workSourceKey, this.sourceLinks.names()),
    repositories: linkedTabCount(this.repositoriesQuery.data(), (repository) => repository.id, this.repositoryLinks.names()),
    forges: tabCount(this.forgesQuery.data()),
    credentials: tabCount(this.credentialsQuery.data()?.credentials),
    secrets: tabCount(this.secretsQuery.data()),
    changes: changesTotal(this.changesQuery.data()?.pages),
  }));
}
