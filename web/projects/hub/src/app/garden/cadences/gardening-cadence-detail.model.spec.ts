import { formatAbsolute } from 'fleet/core';
import { describe, expect, it } from 'vitest';

import {
  gardenCadence,
  gardenCadenceAttention,
  gardenCadenceErrand,
  gardenChore,
  gardenErrandRun,
} from '../core/cadence.builders';
import {
  cadenceByRef,
  cadenceChore,
  cadenceLifecycleCapture,
  cadenceOverrideRetired,
  cadencePanelVm,
  choreFormVm,
  choreScopeOptions,
  choreScopesState,
  errandRow,
  routineIdBySlug,
  whileEditing,
} from './gardening-cadence-detail.model';

const NIGHTLY = gardenChore();
/** A chore whose mode this build does not know — it renders raw. */
const ODD = gardenChore({
  id: 'chr_2',
  key: 'odd',
  routine: 'docs',
  scopes: ['web', 'hub'],
  mode: { kind: 'unknown', raw: 'sampled' },
  promote: false,
  note: 'keep',
});

describe('cadenceByRef', () => {
  it('resolves a slug against the list under a lens', () => {
    const cadences = [gardenCadence({ slug: 'evening' })];
    expect(cadenceByRef({ project: null, slug: 'evening' }, cadences)?.slug).toBe('evening');
    expect(cadenceByRef({ project: null, slug: 'gone' }, cadences)).toBeNull();
    expect(cadenceByRef(null, cadences)).toBeNull();
  });

  it('resolves a same-slug cadence in the project the reference names, on All', () => {
    const blizzard = gardenCadence({ slug: 'evening', projectSlug: 'blizzard', projectId: 'p_b' });
    const winter = gardenCadence({ slug: 'evening', projectSlug: 'winter', projectId: 'p_w' });
    expect(cadenceByRef({ project: 'winter', slug: 'evening' }, [blizzard, winter])).toBe(winter);
    expect(cadenceByRef({ project: 'gone', slug: 'evening' }, [blizzard, winter])).toBeNull();
  });
});

describe('cadenceOverrideRetired', () => {
  it('reads the pending direction for this cadence only', () => {
    const cadence = gardenCadence({ slug: 'evening' });
    expect(cadenceOverrideRetired(cadence, [{ cadenceId: cadence.id, revision: 1, retired: true }])).toBe(true);
    expect(cadenceOverrideRetired(cadence, [{ cadenceId: 'cad_other', revision: 1, retired: true }])).toBeNull();
    expect(cadenceOverrideRetired(null, [])).toBeNull();
  });
});

describe('errandRow', () => {
  it('carries the scope, state, last run, due, and why it is stopped', () => {
    const run = gardenErrandRun();
    expect(
      errandRow(
        gardenCadenceErrand({
          scope: 'gone',
          state: 'stopped',
          dueAt: null,
          lastRun: run,
          attention: [{ chore: 'nightly', scope: 'gone', reason: 'scope_unknown' }],
        }),
      ),
    ).toEqual({
      scope: 'gone',
      label: 'stopped',
      tone: 'stale',
      lastRunChunkId: run.chunkId,
      lastRunAt: run.scheduledAt,
      dueAt: null,
      attention: 'the scope does not exist',
    });
  });

  it('renders a state this build does not know raw, in the idle tone', () => {
    const row = errandRow(gardenCadenceErrand({ state: { kind: 'unknown', raw: 'parked' } }));
    expect(row.label).toBe('parked');
    expect(row.tone).toBe('idle');
  });
});

describe('cadencePanelVm', () => {
  const cadence = gardenCadence({
    slug: 'evening',
    chores: [NIGHTLY, ODD],
    attention: [gardenCadenceAttention(), gardenCadenceAttention({ chore: null, scope: null, reason: 'no_chores' })],
  });

  it('carries only the next moment, as full local text', () => {
    const vm = cadencePanelVm(cadence, null, undefined)!;
    expect(vm.nextMoment).toEqual({ iso: cadence.nextMoments[0], text: formatAbsolute(cadence.nextMoments[0]) });
  });

  it('has no next moment when the hub names none', () => {
    expect(cadencePanelVm({ ...cadence, nextMoments: [] }, null, undefined)!.nextMoment).toBeNull();
  });

  it('marks only a chore over every linked scope as all-scoped, and carries its id', () => {
    const withDefault = { ...cadence, chores: [NIGHTLY, ODD, gardenChore({ id: 'chr_3', key: 'dflt', scopes: null })] };
    const chores = cadencePanelVm(withDefault, null, undefined)!.chores;
    expect(chores.map((c) => [c.id, c.allScopes])).toEqual([
      ['chr_1', true],
      ['chr_2', false],
      ['chr_3', false],
    ]);
  });

  it('lists what needs attention, an unknown reason raw', () => {
    const vm = cadencePanelVm(
      { ...cadence, attention: [...cadence.attention, gardenCadenceAttention({ reason: { kind: 'unknown', raw: 'mystery' } })] },
      null,
      undefined,
    )!;
    expect(vm.attention).toEqual([
      { chore: 'nightly', scope: 'gone', reason: 'the scope does not exist' },
      { chore: null, scope: null, reason: 'the cadence keeps no chore' },
      { chore: 'nightly', scope: 'gone', reason: 'mystery' },
    ]);
  });

  it('holds each chore’s errands loading until they are read, then that chore’s own', () => {
    expect(cadencePanelVm(cadence, null, undefined)!.chores.map((c) => c.errandsState)).toEqual(['loading', 'loading']);
    const vm = cadencePanelVm(cadence, null, [
      gardenCadenceErrand({ chore: 'nightly', scope: 'a' }),
      gardenCadenceErrand({ chore: 'nightly', scope: 'b' }),
      gardenCadenceErrand({ chore: 'odd', scope: 'web' }),
    ])!;
    expect(vm.chores[0].errands?.map((e) => e.scope)).toEqual(['a', 'b']);
    expect(vm.chores[1].errands?.map((e) => e.scope)).toEqual(['web']);
    expect(vm.chores[1].mode).toBe('sampled');
  });

  it('derives each chore state from the query and its filtered errands, including a background refetch', () => {
    const errands = [gardenCadenceErrand({ chore: 'nightly', scope: 'a' })];
    const query = (pending: boolean, error: boolean) => ({ isPending: () => pending, isError: () => error });
    expect(cadencePanelVm(cadence, null, undefined, query(true, false))!.chores.map((c) => c.errandsState)).toEqual(['loading', 'loading']);
    expect(cadencePanelVm(cadence, null, undefined, query(false, true))!.chores.map((c) => c.errandsState)).toEqual(['error', 'error']);
    const refetch = { ...query(false, false), isFetching: () => true };
    expect(cadencePanelVm(cadence, null, errands, refetch)!.chores.map((c) => c.errandsState)).toEqual(['ready', 'empty']);
    expect(cadencePanelVm(cadence, null, [], query(false, false))!.chores.map((c) => c.errandsState)).toEqual(['empty', 'empty']);
  });

  it('renders the pending lifecycle, keeping the real flag', () => {
    const vm = cadencePanelVm(cadence, true, undefined)!;
    expect(vm.retired).toBe(false);
    expect(vm.renderedRetired).toBe(true);
  });

  it('is null with no cadence', () => {
    expect(cadencePanelVm(null, null, undefined)).toBeNull();
  });
});

describe('whileEditing', () => {
  it('hands out the tree only while a baseline is held', () => {
    const tree = { field: 'tree' };
    expect(whileEditing(null, tree)).toBeNull();
    expect(whileEditing({ id: 'cad_evening', revision: 1 }, tree)).toBe(tree);
  });
});

describe('choreFormVm', () => {
  it('hands out the key, tree, and scope options only while a session is held', () => {
    const tree = { field: 'tree' };
    expect(choreFormVm(null, tree, ['web'], 'ready')).toBeNull();
    const session = { key: 'nightly', baseline: { cadenceId: 'cad_evening', revision: 1, draft: [] } };
    expect(choreFormVm(session as never, tree, ['web'], 'loading')).toEqual({
      key: 'nightly',
      form: tree,
      scopeOptions: ['web'],
      scopesState: 'loading',
    });
  });
});

describe('routineIdBySlug', () => {
  it('resolves a trimmed slug to its routine id, else null', () => {
    const routines = [{ id: 'rt_1', slug: 'nightly', projectId: null, projectSlug: null }];
    expect(routineIdBySlug(' nightly ', routines, null)).toBe('rt_1');
    expect(routineIdBySlug('gone', routines, null)).toBeNull();
    expect(routineIdBySlug('nightly', [], null)).toBeNull();
  });

  it("resolves a same-slug routine inside the cadence's own project, never another project's", () => {
    const routines = [
      { id: 'rt_b', slug: 'nightly', projectId: 'p_b', projectSlug: 'blizzard' },
      { id: 'rt_w', slug: 'nightly', projectId: 'p_w', projectSlug: 'winter' },
    ];
    expect(routineIdBySlug('nightly', routines, { projectId: 'p_w', projectSlug: 'winter' })).toBe('rt_w');
    expect(routineIdBySlug('nightly', routines, { projectId: 'p_b', projectSlug: 'blizzard' })).toBe('rt_b');
  });
});

describe('choreScopeOptions', () => {
  it('offers the linked scopes first, then any chosen one no longer linked, once each', () => {
    expect(choreScopeOptions(['web', 'hub'], ['hub', 'old'])).toEqual(['web', 'hub', 'old']);
    expect(choreScopeOptions([], ['old'])).toEqual(['old']);
    expect(choreScopeOptions(['web'], [])).toEqual(['web']);
  });
});

describe('choreScopesState', () => {
  const query = (isPending: boolean, isError: boolean) => ({ isPending: () => isPending, isError: () => isError });
  const settled = query(false, false);

  it('is loading or unavailable while the routine list is', () => {
    expect(choreScopesState(query(true, false), null, settled, ['web'])).toBe('loading');
    expect(choreScopesState(query(false, true), null, settled, ['web'])).toBe('error');
  });

  it("follows the routine's linked-scopes read once the list names the routine", () => {
    expect(choreScopesState(settled, 'rt_1', query(true, false), [])).toBe('loading');
    expect(choreScopesState(settled, 'rt_1', query(false, true), [])).toBe('error');
    expect(choreScopesState(settled, 'rt_1', settled, [])).toBe('empty');
    expect(choreScopesState(settled, 'rt_1', settled, ['web'])).toBe('ready');
  });

  it('owes no read for a routine the list does not name — only the chosen scopes are offered', () => {
    const disabled = query(true, false);
    expect(choreScopesState(settled, null, disabled, [])).toBe('empty');
    expect(choreScopesState(settled, null, disabled, ['old'])).toBe('ready');
  });
});

describe('cadenceChore', () => {
  it('finds the keyed chore on the shown cadence, else null', () => {
    const cadence = gardenCadence({ slug: 'evening', chores: [NIGHTLY] });
    expect(cadenceChore(cadence, NIGHTLY.key)?.key).toBe(NIGHTLY.key);
    expect(cadenceChore(cadence, 'gone')).toBeNull();
    expect(cadenceChore(null, NIGHTLY.key)).toBeNull();
  });
});

describe('cadenceLifecycleCapture', () => {
  it('captures the cadence id and its revision, and nothing with no cadence', () => {
    expect(cadenceLifecycleCapture(gardenCadence({ slug: 'evening', revision: 4 }))).toEqual({ cadenceId: 'cad_evening', revision: 4 });
    expect(cadenceLifecycleCapture(null)).toBeNull();
  });
});
