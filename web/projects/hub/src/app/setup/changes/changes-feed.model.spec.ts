import { describe, expect, it } from 'vitest';

import type { ConfigChange } from '../../core/config-history/config-history.domain';

import {
  changeOpLook,
  deepLinkStep,
  type DeepLinkState,
  feedChange,
  feedChanges,
  type FeedChangeVm,
  feedDays,
  feedEmptyText,
  feedFilterOptions,
  type FeedFieldVm,
  filterFeed,
  foldsFields,
  KIND_OPTIONS,
  narrowsLoaded,
  recordNames,
  visibleFields,
} from './changes-feed.model';

function change(id: number, overrides: Partial<ConfigChange> = {}): ConfigChange {
  return {
    id,
    revision: 2,
    actor: 'pgross',
    door: 'cli',
    actor_name: null,
    apply_id: null,
    record_label: null,
    op: 'edit',
    record_kind: 'repository',
    record_key: 'winter',
    recorded_at: '2026-01-01T12:00:00',
    diff: [{ field: 'base_branch', old: 'master', new: 'main', old_label: null, new_label: null }],
    ...overrides,
  };
}

const NO_NAMES: ReadonlyMap<string, string> = new Map();

function card(id: number, overrides: Partial<ConfigChange> = {}): FeedChangeVm {
  return feedChange(change(id, overrides), NO_NAMES);
}

function fields(n: number): readonly FeedFieldVm[] {
  return Array.from({ length: n }, (_, i) => ({ field: `f${i}`, old: '', new: '' }));
}

describe('changeOpLook', () => {
  it('reads each hub op as its glyph and tone, enable as a create', () => {
    expect(['create', 'enable', 'edit', 'replace', 'retire'].map((op) => changeOpLook(op))).toEqual([
      { icon: 'create', tone: 'done' }, { icon: 'create', tone: 'done' },
      { icon: 'edit', tone: 'spawning' }, { icon: 'edit', tone: 'spawning' },
      { icon: 'retire', tone: 'stale' },
    ]);
  });

  it('reads an op this build does not know as neutral', () => {
    expect(changeOpLook('archive')).toEqual({ icon: 'other', tone: 'idle' });
  });
});

describe('feedChange', () => {
  it('names the record by its label, else a resolved id, else its key, and links it', () => {
    expect(card(1, { record_label: 'Winter' }).name).toBe('Winter');
    expect(feedChange(change(1, { record_key: 'r_1' }), new Map([['r_1', 'winter']])).name).toBe('winter');
    const vm = card(1);
    expect([vm.name, vm.kindLabel, vm.route, vm.icon, vm.color, vm.created]).toEqual(['winter', 'repository', ['/setup', 'repositories', 'winter'], 'edit', 'var(--cyan)', false]);
  });

  it('routes an urgency to its Setup page', () => {
    expect(card(1, { record_kind: 'urgency', record_key: 'high' }).route).toEqual(['/setup', 'urgencies', 'high']);
  });

  it('reads the tenant settings record as tenant settings', () => {
    expect(card(1, { record_kind: 'tenant_settings' }).sentence).toBe('tenant settings changed');
  });

  it('reads a nameless record kind as a sentence with no name or route', () => {
    const vm = card(1, { record_kind: 'urgency_order' });
    expect([vm.sentence, vm.name, vm.route]).toEqual(['urgency order changed', null, null]);
  });

  it('resolves diff values through their labels or the name map and formats the rest', () => {
    const vm = feedChange(change(1, {
      diff: [
        { field: 'forge', old: 'f_1', new: 'f_2', old_label: null, new_label: 'GitLab' },
        { field: 'scopes', old: null, new: ['a'], old_label: null, new_label: null },
      ],
    }), new Map([['f_1', 'github']]));
    expect(vm.fields).toEqual([{ field: 'forge', old: 'github', new: 'GitLab' }, { field: 'scopes', old: '—', new: '["a"]' }]);
  });

  it('names its actor and the keys a deep link may use', () => {
    const vm = card(7, { actor_name: 'Alice', apply_id: 'apl_1' });
    expect([vm.actor, vm.actorId, vm.keys]).toEqual(['Alice', 'pgross', ['7', 'apply-apl_1']]);
  });

  it('notes a value replace with no diff as its revision step', () => {
    expect(card(1, { op: 'replace', revision: 3, diff: [] }).note).toBe('value r2 → r3');
    expect(card(1).note).toBeNull();
  });
});

describe('feedChanges', () => {
  it('maps every change in order', () => {
    expect(feedChanges([change(2), change(1)], NO_NAMES).map((c) => c.id)).toEqual([2, 1]);
  });
});

describe('feedDays', () => {
  it('groups consecutive changes by local day and labels today, yesterday, and older days', () => {
    const days = feedDays([
      card(4, { recorded_at: '2026-03-10T15:00:00' }),
      card(3, { recorded_at: '2026-03-10T09:00:00' }),
      card(2, { recorded_at: '2026-03-09T09:00:00' }),
      card(1, { recorded_at: '2025-12-31T09:00:00' }),
    ], new Date(2026, 2, 10, 12));
    expect(days.map((d) => [d.day, d.changes.map((c) => c.id)])).toEqual([
      ['2026-03-10', [4, 3]], ['2026-03-09', [2]], ['2025-12-31', [1]],
    ]);
    expect(days.slice(0, 2).map((d) => d.label)).toEqual(['Today', 'Yesterday']);
    expect(days[2].label).toContain('2025');
  });

  it('reads yesterday across a month boundary', () => {
    expect(feedDays([card(1, { recorded_at: '2026-02-28T09:00:00' })], new Date(2026, 2, 1, 12))[0].label).toBe('Yesterday');
  });
});

describe('filterFeed', () => {
  const all = [card(1, { actor: 'a', door: 'cli', op: 'edit' }), card(2, { actor: 'b', door: 'web', op: 'create' })];

  it('keeps every change with no filter set', () => {
    expect(filterFeed(all, { actor: '', door: '', op: '' })).toHaveLength(2);
  });

  it('narrows by actor, door, and op together', () => {
    expect(filterFeed(all, { actor: 'b', door: '', op: '' }).map((c) => c.id)).toEqual([2]);
    expect(filterFeed(all, { actor: '', door: 'cli', op: 'create' })).toEqual([]);
  });
});

describe('recordNames', () => {
  it('maps urgency ids to names and catalogue ids to slugs, falling back to names', () => {
    const names = recordNames([{ id: 'u_1', name: 'high' }], {
      repositories: [{ id: 'r_1', slug: 'winter', name: 'Winter' } as never],
      forges: [{ id: 'f_1', slug: '', name: 'GitHub' } as never],
    });
    expect([...names]).toEqual([['u_1', 'high'], ['r_1', 'winter'], ['f_1', 'GitHub']]);
  });
});

describe('filter options', () => {
  it('offers every record kind after the catch-all, sorted by label', () => {
    expect(KIND_OPTIONS[0]).toEqual({ value: '', label: 'Kind', testid: 'changes-kind-all' });
    const labels = KIND_OPTIONS.slice(1).map((o) => o.label);
    expect(labels).toEqual([...labels].sort((a, b) => a.localeCompare(b)));
    expect(KIND_OPTIONS.some((o) => o.value === 'urgency')).toBe(true);
  });

  it('offers each loaded actor, door, and op once, sorted by label', () => {
    const options = feedFilterOptions([
      card(1, { actor: 'u2', actor_name: 'Zed', door: 'web' }),
      card(2, { actor: 'u1', actor_name: 'Alice', op: 'create' }),
      card(3, { actor: 'u2', actor_name: 'Zed' }),
    ], { actor: '', door: '', op: '' });
    expect(options.actor).toEqual([
      { value: '', label: 'Actor', testid: 'changes-actor-all' },
      { value: 'u1', label: 'Alice', testid: 'changes-actor-u1' },
      { value: 'u2', label: 'Zed', testid: 'changes-actor-u2' },
    ]);
    expect(options.door.map((o) => o.value)).toEqual(['', 'cli', 'web']);
    expect(options.op.map((o) => o.label)).toEqual(['Operation', 'create', 'edit']);
  });

  it('keeps offering a chosen value the loaded changes no longer carry', () => {
    const options = feedFilterOptions([card(1, { door: 'cli' })], { actor: '', door: 'web', op: '' });
    expect(options.door.map((o) => o.value)).toEqual(['', 'cli', 'web']);
    expect(options.actor.map((o) => o.value)).toEqual(['', 'pgross']);
  });
});

describe('narrowsLoaded', () => {
  it('is set by actor, door, or op, not by kind', () => {
    expect(narrowsLoaded({ kind: 'urgency', actor: '', door: '', op: '' })).toBe(false);
    expect(narrowsLoaded({ kind: '', actor: '', door: 'cli', op: '' })).toBe(true);
  });
});

describe('feedEmptyText', () => {
  it('reads nothing recorded, nothing of the kind, or nothing matching', () => {
    expect(feedEmptyText(0, '')).toBe('No configuration changes recorded.');
    expect(feedEmptyText(0, 'urgency')).toBe('No changes of this kind recorded.');
    expect(feedEmptyText(5, 'urgency')).toBe('No changes match these filters.');
  });
});

describe('field folding', () => {
  it('shows a few fields whole', () => {
    expect(visibleFields(fields(4), false)).toHaveLength(4);
    expect(foldsFields(fields(4), false)).toBe(false);
  });

  it('folds past the threshold to leave room for the "+N more" line, until expanded', () => {
    expect(visibleFields(fields(6), false)).toHaveLength(3);
    expect(foldsFields(fields(6), false)).toBe(true);
    expect(visibleFields(fields(6), true)).toHaveLength(6);
    expect(foldsFields(fields(6), true)).toBe(false);
  });
});

describe('deepLinkStep', () => {
  const base: DeepLinkState = {
    key: '7', scrolledTo: null, changes: [card(9), card(8)], pending: false, fetching: false, pages: 1, hasMore: true,
  };

  it('idles with no key or once scrolled to it', () => {
    expect(deepLinkStep({ ...base, key: null })).toBe('idle');
    expect(deepLinkStep({ ...base, scrolledTo: '7' })).toBe('idle');
  });

  it('waits for the first page', () => {
    expect(deepLinkStep({ ...base, pending: true })).toBe('wait');
  });

  it('scrolls to a loaded change, by id or apply key', () => {
    expect(deepLinkStep({ ...base, key: '8' })).toBe('scroll');
    expect(deepLinkStep({ ...base, key: 'apply-a', changes: [card(1, { apply_id: 'a' })] })).toBe('scroll');
  });

  it('pages back up to the cap, then reports the change missing once fetching settles', () => {
    expect(deepLinkStep(base)).toBe('load');
    expect(deepLinkStep({ ...base, pages: 10 })).toBe('missing');
    expect(deepLinkStep({ ...base, hasMore: false, fetching: true })).toBe('wait');
    expect(deepLinkStep({ ...base, hasMore: false })).toBe('missing');
  });
});
