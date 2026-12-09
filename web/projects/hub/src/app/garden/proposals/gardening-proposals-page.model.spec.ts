import { fixtureInstant } from 'fleet/testing';

import type { Proposal } from '../core/proposal.domain';
import { gardenProposal, gardenProposalClosure } from '../core/proposal.builders';
import { gardenRoutine } from '../core/routine.builders';

import {
  ALL_CLASSES,
  ALL_ROUTINES,
  CLASS_VALUE_PREFIX,
  SHOW_ALL,
  classChipValue,
  classParam,
  filterProposals,
  isGardenProposalWaiting,
  pendingClosureIds,
  proposalClassChips,
  proposalListRows,
  proposalRoute,
  proposalSelectionTarget,
  proposalRoutineChips,
  routineParam,
  showParam,
  waitingChipValue,
  type ProposalFilters,
} from './gardening-proposals-page.model';

const CREATED_AT = fixtureInstant(-24 * 3600);

function proposal(overrides: Partial<Proposal> = {}): Proposal {
  return gardenProposal({
    id: 'gp_1',
    routineSlug: 'comments',
    proposalClass: 'stale-docstring',
    title: 'Fix the docstring',
    body: 'b',
    createdAt: CREATED_AT,
    ...overrides,
  });
}

const PASSED = gardenProposalClosure({ closedBy: 'op', reason: null });

const NO_FILTERS: ProposalFilters = { waitingOnly: false, cls: null, routine: null, closing: new Set() };

describe('isGardenProposalWaiting', () => {
  it('is waiting when the proposal carries no closure', () => {
    expect(isGardenProposalWaiting(proposal({ closure: null }))).toBe(true);
  });

  it('is not waiting once a closure is recorded', () => {
    expect(isGardenProposalWaiting(proposal({ closure: PASSED }))).toBe(false);
  });
});

describe('pendingClosureIds', () => {
  it('collects the proposal ids of every pending pass and accept', () => {
    const ids = pendingClosureIds(
      [{ proposalId: 'gp_1', reason: 'r' }],
      [
        { proposalId: 'gp_2', mintWorkItem: true },
        { proposalId: 'gp_1', mintWorkItem: false },
      ],
    );
    expect([...ids].sort()).toEqual(['gp_1', 'gp_2']);
  });

  it('is empty with nothing in flight', () => {
    expect(pendingClosureIds([], []).size).toBe(0);
  });
});

describe('proposalClassChips', () => {
  it('leads with All, then each distinct class alphabetized and prefixed', () => {
    const chips = proposalClassChips([
      proposal({ proposalClass: 'zeta' }),
      proposal({ proposalClass: 'all' }),
      proposal({ proposalClass: 'zeta' }),
    ]);
    expect(chips).toEqual([
      { value: ALL_CLASSES, label: 'All classes', testid: 'gardening-proposal-class-all' },
      { value: 'class:all', label: 'all', testid: 'gardening-proposal-class-item-all' },
      { value: 'class:zeta', label: 'zeta', testid: 'gardening-proposal-class-item-zeta' },
    ]);
  });

  it('offers only All on an empty docket', () => {
    expect(proposalClassChips([]).map((c) => c.value)).toEqual([ALL_CLASSES]);
  });
});

describe('classChipValue', () => {
  it('reads the All chip for no class filter', () => {
    expect(classChipValue(null)).toBe(ALL_CLASSES);
  });

  it('prefixes a real class, so a class named all never selects the All chip', () => {
    expect(classChipValue('all')).toBe('class:all');
  });
});

describe('proposalRoutineChips', () => {
  it('leads with All, then each distinct named routine alphabetized, skipping routine-less proposals', () => {
    const chips = proposalRoutineChips([
      proposal({ routineSlug: 'comments' }),
      proposal({ routineSlug: null, origin: 'operator', createdBy: 'alice' }),
      proposal({ routineSlug: 'architecture' }),
      proposal({ routineSlug: 'comments' }),
    ], []);
    expect(chips).toEqual([
      { value: ALL_ROUTINES, label: 'All routines', testid: 'gardening-proposal-routine-all' },
      { value: 'architecture', label: 'architecture', testid: 'gardening-proposal-routine-item-architecture' },
      { value: 'comments', label: 'comments', testid: 'gardening-proposal-routine-item-comments' },
    ]);
  });

  it('keys each chip by slug and labels it with the display name, alphabetized by the label', () => {
    const chips = proposalRoutineChips(
      [proposal({ routineSlug: 'arch' }), proposal({ routineSlug: 'cmt' })],
      [gardenRoutine({ slug: 'arch', name: 'Zoning review' }), gardenRoutine({ slug: 'cmt', name: 'Comment sweep' })],
    );
    expect(chips.slice(1)).toEqual([
      { value: 'cmt', label: 'Comment sweep', testid: 'gardening-proposal-routine-item-cmt' },
      { value: 'arch', label: 'Zoning review', testid: 'gardening-proposal-routine-item-arch' },
    ]);
  });

  describe("two projects' same-slug routines", () => {
    const docket = [
      proposal({ id: 'gp_b', routineSlug: 'nightly', projectId: 'p_b', projectSlug: 'blizzard' }),
      proposal({ id: 'gp_w', routineSlug: 'nightly', projectId: 'p_w', projectSlug: 'winter' }),
      proposal({ id: 'gp_w2', routineSlug: 'nightly', projectId: 'p_w', projectSlug: 'winter' }),
    ];
    const routines = [
      gardenRoutine({ slug: 'nightly', name: 'Nightly (winter)', projectId: 'p_w', projectSlug: 'winter' }),
      gardenRoutine({ slug: 'nightly', name: 'Nightly (blizzard)', projectId: 'p_b', projectSlug: 'blizzard' }),
    ];

    it("are two chips on All, each valued by its project and labelled by its own project's routine", () => {
      expect(proposalRoutineChips(docket, routines, true).slice(1)).toEqual([
        { value: 'blizzard/nightly', label: 'Nightly (blizzard)', testid: 'gardening-proposal-routine-item-blizzard/nightly' },
        { value: 'winter/nightly', label: 'Nightly (winter)', testid: 'gardening-proposal-routine-item-winter/nightly' },
      ]);
    });

    it('stay bare slugs when unqualified, as under a lens', () => {
      const lensed = proposalRoutineChips(docket.slice(1), routines.slice(0, 1));
      expect(lensed.slice(1)).toEqual([
        { value: 'nightly', label: 'Nightly (winter)', testid: 'gardening-proposal-routine-item-nightly' },
      ]);
    });
  });
});

describe('waitingChipValue', () => {
  it('reads waiting under the waiting-only filter and all otherwise', () => {
    expect(waitingChipValue(true)).toBe('waiting');
    expect(waitingChipValue(false)).toBe(SHOW_ALL);
  });
});

describe('filterProposals', () => {
  const waiting = proposal({ id: 'gp_1' });
  const closing = proposal({ id: 'gp_2' });
  const passed = proposal({ id: 'gp_3', closure: PASSED });
  const otherClass = proposal({ id: 'gp_4', proposalClass: 'dead-code', routineSlug: 'architecture' });
  const docket = [waiting, closing, passed, otherClass];
  const ids = (ps: readonly Proposal[]) => ps.map((p) => p.id);

  it('keeps everything with no filter, closed and closing alike', () => {
    expect(ids(filterProposals(docket, { ...NO_FILTERS, closing: new Set(['gp_2']) }))).toEqual([
      'gp_1',
      'gp_2',
      'gp_3',
      'gp_4',
    ]);
  });

  it('drops closed and closing proposals under waiting-only', () => {
    expect(ids(filterProposals(docket, { ...NO_FILTERS, waitingOnly: true, closing: new Set(['gp_2']) }))).toEqual([
      'gp_1',
      'gp_4',
    ]);
  });

  it('narrows to one class', () => {
    expect(ids(filterProposals(docket, { ...NO_FILTERS, cls: 'dead-code' }))).toEqual(['gp_4']);
  });

  it('narrows to one routine', () => {
    expect(ids(filterProposals(docket, { ...NO_FILTERS, routine: { project: null, slug: 'comments' } }))).toEqual(['gp_1', 'gp_2', 'gp_3']);
  });

  it('keeps no proposal that names no routine once a routine is chosen', () => {
    const operator = proposal({ id: 'gp_op', routineSlug: null });
    expect(ids(filterProposals([operator], { ...NO_FILTERS, routine: { project: null, slug: 'comments' } }))).toEqual([]);
  });

  describe("over two projects' same-slug routines", () => {
    const mixed = [
      proposal({ id: 'gp_b', routineSlug: 'nightly', projectId: 'p_b', projectSlug: 'blizzard' }),
      proposal({ id: 'gp_w', routineSlug: 'nightly', projectId: 'p_w', projectSlug: 'winter' }),
      proposal({ id: 'gp_x', routineSlug: 'weekly', projectId: 'p_w', projectSlug: 'winter' }),
    ];

    it("narrows a project-qualified routine to that project's proposals alone", () => {
      expect(ids(filterProposals(mixed, { ...NO_FILTERS, routine: { project: 'winter', slug: 'nightly' } }))).toEqual(['gp_w']);
      expect(ids(filterProposals(mixed, { ...NO_FILTERS, routine: { project: 'blizzard', slug: 'nightly' } }))).toEqual(['gp_b']);
    });

    it('narrows a bare slug, a lensed link, by the slug alone', () => {
      expect(ids(filterProposals(mixed, { ...NO_FILTERS, routine: { project: null, slug: 'nightly' } }))).toEqual(['gp_b', 'gp_w']);
    });
  });
});

describe('proposalListRows', () => {
  it('maps each proposal, reading waiting off its closure', () => {
    expect(proposalListRows([proposal(), proposal({ id: 'gp_3', closure: PASSED })], () => null)).toEqual([
      {
        proposalId: 'gp_1',
        title: 'Fix the docstring',
        proposalClass: 'stale-docstring',
        waiting: true,
        createdAt: CREATED_AT,
        project: null,
      },
      {
        proposalId: 'gp_3',
        title: 'Fix the docstring',
        proposalClass: 'stale-docstring',
        waiting: false,
        createdAt: CREATED_AT,
        project: null,
      },
    ]);
  });
});

describe('proposalSelectionTarget', () => {
  const ROWS = ['p1', 'p2'];

  it('stays while the list read has not settled', () => {
    expect(proposalSelectionTarget(false, 'gone', [], false)).toBeNull();
    expect(proposalSelectionTarget(false, null, ROWS, false)).toBeNull();
  });

  it('stays on a routed proposal the filters keep', () => {
    expect(proposalSelectionTarget(true, 'p2', ROWS, false)).toBeNull();
    expect(proposalSelectionTarget(true, 'p2', ROWS, true)).toBeNull();
  });

  it('moves an excluded proposal to the first row on desktop', () => {
    expect(proposalSelectionTarget(true, 'gone', ROWS, false)).toEqual({ proposalId: 'p1' });
  });

  it('opens the first row from a bare route on desktop', () => {
    expect(proposalSelectionTarget(true, null, ROWS, false)).toEqual({ proposalId: 'p1' });
  });

  it('returns an excluded proposal to the bare docket when no row remains on desktop', () => {
    expect(proposalSelectionTarget(true, 'gone', [], false)).toEqual({ proposalId: null });
  });

  it('stays on a bare route over an empty docket on desktop', () => {
    expect(proposalSelectionTarget(true, null, [], false)).toBeNull();
  });

  it('keeps a routed proposal an open closing dialog holds, though the filters exclude it', () => {
    expect(proposalSelectionTarget(true, 'gone', ROWS, false, 'gone')).toBeNull();
    expect(proposalSelectionTarget(true, 'gone', [], true, 'gone')).toBeNull();
    expect(proposalSelectionTarget(true, 'gone', ROWS, false, 'p2')).toEqual({ proposalId: 'p1' });
  });

  it('returns an excluded proposal to the docket on mobile and leaves a bare route there', () => {
    expect(proposalSelectionTarget(true, 'gone', ROWS, true)).toEqual({ proposalId: null });
    expect(proposalSelectionTarget(true, null, ROWS, true)).toBeNull();
  });
});

describe('classParam', () => {
  it('drops the param for all classes and unprefixes a real class', () => {
    expect(classParam(ALL_CLASSES)).toBeNull();
    expect(classParam(`${CLASS_VALUE_PREFIX}stale-docstring`)).toBe('stale-docstring');
    expect(classParam(`${CLASS_VALUE_PREFIX}all`)).toBe('all');
  });
});

describe('routineParam', () => {
  it('drops the param for all routines and keeps a routine slug', () => {
    expect(routineParam(ALL_ROUTINES)).toBeNull();
    expect(routineParam('comments')).toBe('comments');
  });
});

describe('showParam', () => {
  it('widens to every proposal only for the all chip', () => {
    expect(showParam(SHOW_ALL)).toBe(SHOW_ALL);
    expect(showParam('waiting')).toBeNull();
  });
});

describe('proposalRoute', () => {
  it('routes to the bare docket or to the named proposal', () => {
    expect(proposalRoute(null)).toEqual(['/gardening', 'proposals']);
    expect(proposalRoute('gp_1')).toEqual(['/gardening', 'proposals', 'gp_1']);
  });
});
