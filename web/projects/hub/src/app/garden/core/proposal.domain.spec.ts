import { gardenProposal, gardenProposalClosure } from './proposal.builders';
import { type ProposalClosure, acceptedItemPointer, isGardenProposalWaiting } from './proposal.domain';

function closure(overrides: Partial<ProposalClosure> = {}): ProposalClosure {
  return gardenProposalClosure({ kind: 'accepted', itemOutcome: 'minted', source: 'blizzard', ref: 'ch_7', ...overrides });
}

describe('isGardenProposalWaiting', () => {
  it('is waiting when the proposal carries no closure', () => {
    expect(isGardenProposalWaiting(gardenProposal({ id: 'gp_1', closure: null }))).toBe(true);
  });

  it('is not waiting once a closure is recorded', () => {
    expect(isGardenProposalWaiting(gardenProposal({ id: 'gp_1', closure: gardenProposalClosure() }))).toBe(false);
  });
});

describe('acceptedItemPointer', () => {
  it('reads null with no closure', () => {
    expect(acceptedItemPointer(null)).toBeNull();
    expect(acceptedItemPointer(undefined)).toBeNull();
  });

  it('reads null for a passed proposal', () => {
    expect(acceptedItemPointer(closure({ kind: 'passed', itemOutcome: null }))).toBeNull();
  });

  it('reads null for an accepted proposal whose item was not minted', () => {
    expect(acceptedItemPointer(closure({ itemOutcome: 'declined' }))).toBeNull();
  });

  it('names the minted item by source and ref', () => {
    expect(acceptedItemPointer(closure())).toEqual({ source: 'blizzard', ref: 'ch_7' });
  });
});
