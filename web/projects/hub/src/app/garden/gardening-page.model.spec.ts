import type { Proposal } from './core/proposal.domain';
import { gardenProposal, gardenProposalClosure } from './core/proposal.builders';
import { gardenSurfaceCounts, gardenSurfaceTabs, surfaceLabel, surfaceOf, waitingProposalCount } from './gardening-page.model';

function proposal(id: string, closed: boolean): Proposal {
  return gardenProposal({ id, closure: closed ? gardenProposalClosure({ closedBy: 'op', reason: null }) : null });
}

describe('waitingProposalCount', () => {
  it('counts only proposals with no closure', () => {
    expect(waitingProposalCount([proposal('gp_1', false), proposal('gp_2', true), proposal('gp_3', false)])).toBe(2);
  });

  it('reads zero for an empty docket', () => {
    expect(waitingProposalCount([])).toBe(0);
  });
});

describe('surfaceOf and surfaceLabel', () => {
  it('gives runs and findings a surface each', () => {
    expect(surfaceOf('runs')).toBe('runs');
    expect(surfaceOf('findings')).toBe('findings');
    expect(surfaceLabel('runs')).toBe('Runs');
    expect(surfaceLabel('findings')).toBe('Findings');
    expect(surfaceLabel('scopes')).toBe('Scopes');
  });

  it('names no surface for a missing or unknown tab', () => {
    expect(surfaceOf(null)).toBeNull();
    expect(surfaceLabel('nope')).toBeNull();
  });
});

describe('gardenSurfaceTabs', () => {
  it('orders the six tabs, omitting a total badge for paged findings', () => {
    expect(gardenSurfaceTabs({ scopes: 4, routines: 2, cadences: 1, runs: null, findings: null, proposals: 3 })).toEqual([
      { surface: 'scopes', label: 'Scopes', count: 4 },
      { surface: 'routines', label: 'Routines', count: 2 },
      { surface: 'cadences', label: 'Cadences', count: 1 },
      { surface: 'runs', label: 'Runs', count: null },
      { surface: 'findings', label: 'Findings', count: null },
      { surface: 'proposals', label: 'Proposals', count: 3 },
    ]);
  });
});

describe('gardenSurfaceCounts', () => {
  it('counts complete lists and waiting proposals, but not paged findings', () => {
    expect(
      gardenSurfaceCounts({
        scopes: [{}, {}],
        routines: [{}],
        cadences: [{}, {}, {}],
        runs: [],
        proposals: [proposal('gp_1', false), proposal('gp_2', true)],
      }),
    ).toEqual({ scopes: 2, routines: 1, cadences: 3, runs: 0, findings: null, proposals: 1 });
  });

  it('leaves a count out until its read answers', () => {
    expect(gardenSurfaceCounts({ scopes: undefined, routines: undefined, cadences: undefined, runs: undefined, proposals: undefined })).toEqual({
      scopes: null,
      routines: null,
      cadences: null,
      runs: null,
      findings: null,
      proposals: null,
    });
  });
});
