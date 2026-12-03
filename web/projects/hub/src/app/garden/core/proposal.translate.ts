// bzh:frontend-domain-boundary — the one place the garden proposal wire is read; an unforeseen vocabulary value
// becomes an `Unknown` here and renders as itself (bzh:frontend-open-vocabulary).
import { openLookup, openUnknown, type Open } from 'fleet/core';
import { type GardenProposalClosureView, type GardenProposalView, hubApi } from 'fleet/hub-api';

import type { Proposal, ProposalClosure, ProposalClosureKind, ProposalItemOutcome, ProposalOrigin } from './proposal.domain';

/** Who raised a proposal, as the domain holds it. */
export const proposalOriginOf = openLookup<hubApi.GardenProposalOrigin, Open<ProposalOrigin>>(
  { [hubApi.GardenProposalOrigin.ROUTINE_RUN]: 'routine-run', [hubApi.GardenProposalOrigin.OPERATOR]: 'operator' },
  openUnknown,
);

const closureKindOf = openLookup<hubApi.GardenProposalClosureKind, Open<ProposalClosureKind>>(
  { [hubApi.GardenProposalClosureKind.PASSED]: 'passed', [hubApi.GardenProposalClosureKind.ACCEPTED]: 'accepted' },
  openUnknown,
);

const itemOutcomeOf = openLookup<hubApi.GardenProposalItemOutcome, Open<ProposalItemOutcome>>(
  { [hubApi.GardenProposalItemOutcome.MINTED]: 'minted', [hubApi.GardenProposalItemOutcome.DECLINED]: 'declined' },
  openUnknown,
);

/** A proposal's closure record, read into the domain. */
export function fromGardenProposalClosureView(wire: GardenProposalClosureView): ProposalClosure {
  return {
    kind: closureKindOf(wire.closure),
    closedBy: wire.closed_by,
    closedAt: wire.closed_at,
    reason: wire.reason ?? null,
    itemOutcome: wire.item_outcome == null ? null : itemOutcomeOf(wire.item_outcome),
    source: wire.source ?? null,
    ref: wire.ref ?? null,
  };
}

/** A garden proposal as the hub serves it, read into the domain. */
export function fromGardenProposalView(wire: GardenProposalView): Proposal {
  return {
    id: wire.proposal_id,
    title: wire.title,
    body: wire.body,
    proposalClass: wire.class,
    origin: proposalOriginOf(wire.origin),
    createdBy: wire.created_by ?? null,
    createdAt: wire.created_at,
    routineSlug: wire.routine_name ?? null,
    projectId: wire.project_id ?? null,
    projectSlug: wire.project_slug ?? null,
    findingIds: wire.findings,
    closure: wire.closure == null ? null : fromGardenProposalClosureView(wire.closure),
  };
}
