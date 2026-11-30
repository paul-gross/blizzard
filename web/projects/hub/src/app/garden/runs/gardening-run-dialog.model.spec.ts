import { describe, expect, it } from 'vitest';

import { gardenRoutineBaseline } from '../core/run.builders';
import type { RoutineBaseline } from '../core/run.domain';
import { gardenScope } from '../core/scope.builders';
import type { Scope } from '../core/scope.domain';
import {
  baselineForScope,
  defaultRunScope,
  liveRelatedScopes,
  offeredScopeSlugs,
  orderScopesBySwept,
  sweptScopeSlugs,
} from './gardening-run-dialog.model';

function scope(slug: string, retired = false): Scope {
  return gardenScope({ slug, description: `${slug} scope`, retired });
}

function baseline(scopeSlug: string): RoutineBaseline {
  return gardenRoutineBaseline({ scopeSlug, findingSetId: `fins_${scopeSlug}`, recordedAt: '2026-01-10T00:00:00Z' });
}

const ALPHA = scope('alpha');
const BETA = scope('beta');
const GAMMA = scope('gamma');

describe('liveRelatedScopes', () => {
  it('keeps related, non-retired scopes in their own order', () => {
    expect(liveRelatedScopes([ALPHA, BETA, GAMMA], new Set(['gamma', 'alpha']))).toEqual([ALPHA, GAMMA]);
  });

  it('drops a retired scope even while it is related', () => {
    expect(liveRelatedScopes([ALPHA, scope('beta', true)], new Set(['alpha', 'beta']))).toEqual([ALPHA]);
  });

  it('answers none with nothing related', () => {
    expect(liveRelatedScopes([ALPHA, BETA], new Set())).toEqual([]);
  });
});

describe('sweptScopeSlugs', () => {
  it('collects every baseline scope slug', () => {
    expect([...sweptScopeSlugs([baseline('beta'), baseline('alpha')])]).toEqual(['beta', 'alpha']);
  });

  it('answers an empty set with no baselines', () => {
    expect(sweptScopeSlugs([]).size).toBe(0);
  });
});

describe('orderScopesBySwept', () => {
  it('puts swept scopes first in baseline order, then the rest in their own order', () => {
    const baselines = [baseline('gamma'), baseline('alpha')];
    expect(orderScopesBySwept([ALPHA, BETA, GAMMA], baselines, sweptScopeSlugs(baselines))).toEqual([
      GAMMA,
      ALPHA,
      BETA,
    ]);
  });

  it('drops a baseline whose scope is no longer live', () => {
    const baselines = [baseline('retired-one'), baseline('beta')];
    expect(orderScopesBySwept([ALPHA, BETA], baselines, sweptScopeSlugs(baselines))).toEqual([BETA, ALPHA]);
  });

  it('keeps the live order with no baselines', () => {
    expect(orderScopesBySwept([BETA, ALPHA], [], new Set())).toEqual([BETA, ALPHA]);
  });
});

describe('baselineForScope', () => {
  it('finds the scope\'s baseline, and none for a never-swept scope or no choice', () => {
    const web = gardenRoutineBaseline({ scopeSlug: 'web' });
    expect(baselineForScope([web], 'web')).toBe(web);
    expect(baselineForScope([web], 'hub')).toBeUndefined();
    expect(baselineForScope([web], '')).toBeUndefined();
  });
});

describe('offeredScopeSlugs', () => {
  it('collects the offered scopes by slug', () => {
    expect(offeredScopeSlugs([ALPHA, BETA])).toEqual(new Set(['alpha', 'beta']));
    expect(offeredScopeSlugs([])).toEqual(new Set());
  });
});

describe('defaultRunScope', () => {
  it('defaults to the first offered scope, null while none is offered', () => {
    expect(defaultRunScope([BETA, ALPHA])).toBe('beta');
    expect(defaultRunScope([])).toBeNull();
  });
});
