import { computed, type Signal } from '@angular/core';

import { injectCredentialsQuery } from '../credentials/credentials.query';
import { injectForgeListQuery } from '../forges/forges.query';
import { injectRepositoryListQuery } from '../repositories/repositories.query';
import { injectSecretsQuery } from '../secrets/secrets.query';
import { injectWorkSourcesQuery } from '../work-sources/work-sources.query';
import type { RecordCardCatalogues } from './record-cards.model';

export type RecordCardCatalogueKind = 'repositories' | 'workSources' | 'forges' | 'credentials' | 'secrets';

/**
 * The record lists a page's link cards resolve against — each the shared list read its own admin page
 * holds (retired records included, so a retired link still resolves), injected only for the `kinds` named.
 * Call from an injection context.
 */
export function injectRecordCardCatalogues(kinds: readonly RecordCardCatalogueKind[]): Signal<RecordCardCatalogues> {
  const all = () => true;
  const repositories = kinds.includes('repositories') ? injectRepositoryListQuery(all) : null;
  const workSources = kinds.includes('workSources') ? injectWorkSourcesQuery(all) : null;
  const forges = kinds.includes('forges') ? injectForgeListQuery(all) : null;
  const credentials = kinds.includes('credentials') ? injectCredentialsQuery(all) : null;
  const secrets = kinds.includes('secrets') ? injectSecretsQuery(all) : null;
  return computed(() => ({
    repositories: repositories?.data(),
    workSources: workSources?.data(),
    forges: forges?.data(),
    credentials: credentials?.data()?.credentials,
    secrets: secrets?.data(),
  }));
}
