import { injectQuery } from '@tanstack/angular-query-experimental';

import {
  listGardenProposalsApiGardenProposalsGet,
  listProjectGardenProposalsApiProjectsProjectGardenProposalsGet,
  type GardenProposalView,
} from 'fleet/hub-api';
import { DRAIN_LIMIT, drainPages } from '../../core/paginated-read';
import { lensedKey, hubGardenProposalsKey } from '../../core/query-keys';
import type { Proposal } from '../core/proposal.domain';
import { fromGardenProposalView } from '../core/proposal.translate';
import { type GardenProjectSelection, injectSelectedProject } from '../core/project-selection';

/**
 * The docket read — every garden proposal, open and closed alike: the lensed project's
 * (`GET /api/projects/{project}/garden-proposals`), or on All the tenant's (`GET /api/garden-proposals`), through TanStack Query and the generated hub client
 * (bzh:generated-client). Not yet in the SSE event vocabulary (`HUB_EVENT_TYPES`,
 * `hub/core/live/hub-live-updates.ts`) — like `injectHubGraphsQuery`, a plain query with no
 * `refetchInterval` is correct until a garden event exists to invalidate it. The
 * read is keyset-paginated on the hub; {@link drainPages} follows
 * `next_cursor` to exhaustion so this query still resolves the whole list.
 *
 * `selection` names the project read: the lens (the default), the whole tenant, or one explicit project.
 */
export function injectHubGardenProposalsQuery(selection: () => GardenProjectSelection = () => 'lens') {
  const project = injectSelectedProject(selection);
  return injectQuery(() => {
    const lens = project();
    return {
      queryKey: lensedKey(hubGardenProposalsKey, lens),
      queryFn: (): Promise<GardenProposalView[]> =>
        drainPages(
          (cursor) =>
            lens === null
              ? listGardenProposalsApiGardenProposalsGet({ query: { cursor, limit: DRAIN_LIMIT }, throwOnError: false })
              : listProjectGardenProposalsApiProjectsProjectGardenProposalsGet({
                  path: { project: lens },
                  query: { cursor, limit: DRAIN_LIMIT },
                  throwOnError: false,
                }),
          (page) => page.proposals,
        ),
      select: (wire: GardenProposalView[]): readonly Proposal[] => wire.map(fromGardenProposalView),
    };
  });
}
