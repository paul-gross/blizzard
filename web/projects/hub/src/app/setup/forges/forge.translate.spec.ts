import { readRefusal } from 'fleet/core';
import { forgeDetail } from 'fleet/testing';
import { describe, expect, it } from 'vitest';

import { forge } from './forge.builders';
import { EMPTY_FORGE_DRAFT } from './forge.domain';
import {
  FORGE_REFUSALS,
  fromForgeDetail,
  fromForgeSummary,
  toForgeCreateRequest,
  toForgeDraft,
  toForgeEditBaseline,
  toForgeEditRequest,
} from './forge.translate';

const DRAFT = {
  ...EMPTY_FORGE_DRAFT,
  slug: 'ghe',
  name: 'Enterprise',
  kind: 'github',
  apiBase: 'https://ghe.test/api/v3',
};
const UNSTATED = { rate_reserve_watching_pct: null, rate_reserve_sweeping_pct: null };

describe('fromForgeSummary and fromForgeDetail', () => {
  it('map a summary to the domain, a null web base staying null', () => {
    const wire = forgeDetail({ forge_id: 'frg_1', revision: 2, web_base: null });
    expect(fromForgeSummary(wire)).toEqual({
      id: 'frg_1', slug: 'github', name: 'GitHub', kind: 'github', apiBase: 'https://api.github.com',
      webBase: null, webOrigin: 'https://github.com', watchingReservePct: null, sweepingReservePct: null,
      attemptTimeoutSeconds: null, retryDelaysSeconds: null, revision: 2, retired: false,
    });
  });

  it('map a detail with budgets with and without a secret, and both reference kinds', () => {
    const record = fromForgeDetail(
      forgeDetail({
        created_by_name: 'Ana',
        offered: ['merge'],
        budgets: [
          { bucket: 'core', secret_name: 'gh', authority: 'secret/gh', remaining: 1, limit: 2, reset: 'r' },
          { bucket: 'graphql', secret_name: null, authority: null, remaining: 3, limit: 4, reset: 's' },
        ],
        repositories: [{ kind: 'repository', key: 'repo_1', label: 'blizzard' }],
        work_sources: [{ kind: 'work_source', key: 'wsrc_1', label: null }],
      }),
    );
    expect(record).toMatchObject({
      createdBy: 'usr_1', createdByName: 'Ana', offered: ['merge'],
      budgets: [
        { bucket: 'core', secretName: 'gh', remaining: 1, limit: 2, reset: 'r' },
        { bucket: 'graphql', secretName: null, remaining: 3, limit: 4, reset: 's' },
      ],
      repositories: [{ key: 'repo_1', label: 'blizzard' }],
      workSources: [{ key: 'wsrc_1', label: null }],
    });
  });
});

describe('the edit baseline', () => {
  it('carries the id, the revision, and a draft with a null web base as blank', () => {
    const baseline = toForgeEditBaseline(forge({ revision: 4 }));
    expect(baseline).toEqual({
      id: 'frg_1', revision: 4,
      draft: {
        ...EMPTY_FORGE_DRAFT,
        slug: 'github', name: 'GitHub', kind: 'github', apiBase: 'https://api.github.com',
      },
    });
    expect(toForgeDraft(forge({ webBase: 'https://w.test' })).webBase).toBe('https://w.test');
  });

  it('writes a stated timeout as its number, delays comma-separated, and no retry as none', () => {
    expect(toForgeDraft(forge({ attemptTimeoutSeconds: 12.5, retryDelaysSeconds: [2, 5] })))
      .toMatchObject({ attemptTimeout: '12.5', retryDelays: '2, 5' });
    expect(toForgeDraft(forge({ retryDelaysSeconds: [] })).retryDelays).toBe('none');
  });
});

const created = (request: object) => ({ ok: true, request: { ...request, ...UNSTATED } });
const edited = (request: object) => ({ ok: true, request });

describe('toForgeCreateRequest', () => {
  it('trims every field, keeps the kind, omits a blank name or web base, and sends a default reserve as null', () => {
    expect(toForgeCreateRequest({ ...EMPTY_FORGE_DRAFT, slug: ' ghe ', kind: ' github ', apiBase: ' https://a.test ', name: '  ' }))
      .toEqual(created({ slug: 'ghe', kind: 'github', api_base: 'https://a.test' }));
    expect(toForgeCreateRequest({ ...DRAFT, name: ' E ', webBase: ' https://w.test ' }))
      .toEqual(created({ slug: 'ghe', kind: 'github', api_base: 'https://ghe.test/api/v3', name: 'E', web_base: 'https://w.test' }));
  });

  it('sends each stated reserve, and answers a field error rather than a request for text that is no percentage', () => {
    const draft = { ...DRAFT, watchingReserveDefault: false, watchingReservePct: '30' };
    expect(toForgeCreateRequest(draft)).toMatchObject({
      ok: true, request: { rate_reserve_watching_pct: 30, rate_reserve_sweeping_pct: null },
    });
    expect(toForgeCreateRequest({ ...draft, watchingReservePct: '101' }))
      .toEqual({ ok: false, fields: { watchingReservePct: expect.any(String) } });
  });

  it('leaves out a blank timeout and delays, sends none as no delays, and a list as numbers', () => {
    const blank = toForgeCreateRequest({ ...DRAFT, attemptTimeout: ' ', retryDelays: ' ' });
    expect(blank).toMatchObject({ ok: true });
    expect(blank).not.toHaveProperty('request.attempt_timeout_seconds');
    expect(blank).not.toHaveProperty('request.retry_delays_seconds');
    expect(toForgeCreateRequest({ ...DRAFT, retryDelays: ' None ' }))
      .toMatchObject({ ok: true, request: { retry_delays_seconds: [] } });
    expect(toForgeCreateRequest({ ...DRAFT, attemptTimeout: ' 12 ', retryDelays: '1, 3,0.5' }))
      .toMatchObject({ ok: true, request: { attempt_timeout_seconds: 12, retry_delays_seconds: [1, 3, 0.5] } });
  });
});

describe('toForgeEditRequest', () => {
  const RESERVED = {
    ...DRAFT,
    watchingReserveDefault: false,
    watchingReservePct: '30',
    sweepingReserveDefault: false,
    sweepingReservePct: '60',
  };

  it('sends nothing when nothing changed, trimmed text and equal percentages comparing equal', () => {
    expect(toForgeEditRequest(DRAFT, { ...DRAFT, name: ' Enterprise ' })).toEqual(edited({}));
    expect(toForgeEditRequest(RESERVED, { ...RESERVED, watchingReservePct: '030' })).toEqual(edited({}));
  });

  it('sends a changed name alone', () => {
    expect(toForgeEditRequest(DRAFT, { ...DRAFT, name: 'Other' })).toEqual(edited({ name: 'Other' }));
  });

  it('sends a cleared web base as null and a changed API base as itself', () => {
    const before = { ...DRAFT, webBase: 'https://w.test' };
    expect(toForgeEditRequest(before, { ...before, webBase: '' })).toEqual(edited({ web_base: null }));
    expect(toForgeEditRequest(DRAFT, { ...DRAFT, apiBase: 'https://b.test' }))
      .toEqual(edited({ api_base: 'https://b.test' }));
  });

  it('sends a newly chosen default as null and leaves the other side out', () => {
    expect(toForgeEditRequest(RESERVED, { ...RESERVED, watchingReserveDefault: true }))
      .toEqual(edited({ rate_reserve_watching_pct: null }));
    expect(toForgeEditRequest(RESERVED, { ...RESERVED, sweepingReservePct: '70' }))
      .toEqual(edited({ rate_reserve_sweeping_pct: 70 }));
  });

  it('sends a set timeout and delays, a cleared one as null, none as an empty list, and an equal value not at all', () => {
    expect(toForgeEditRequest(DRAFT, { ...DRAFT, attemptTimeout: '12', retryDelays: '2,5' }))
      .toEqual(edited({ attempt_timeout_seconds: 12, retry_delays_seconds: [2, 5] }));
    const stated = { ...DRAFT, attemptTimeout: '12', retryDelays: '2, 5' };
    expect(toForgeEditRequest(stated, { ...stated, attemptTimeout: '', retryDelays: '' }))
      .toEqual(edited({ attempt_timeout_seconds: null, retry_delays_seconds: null }));
    expect(toForgeEditRequest(stated, { ...stated, retryDelays: 'none' })).toEqual(edited({ retry_delays_seconds: [] }));
    expect(toForgeEditRequest(stated, { ...stated, attemptTimeout: '12.0', retryDelays: '2,5' })).toEqual(edited({}));
  });

  it('never sends the kind', () => {
    expect(toForgeEditRequest(DRAFT, { ...DRAFT, kind: 'gitlab' })).toEqual(edited({}));
  });
});

describe('a one-sided record', () => {
  it('opens as one stated side and one default', () => {
    expect(toForgeDraft(forge({ sweepingReservePct: 60 }))).toMatchObject({
      watchingReserveDefault: true, watchingReservePct: '', sweepingReserveDefault: false, sweepingReservePct: '60',
    });
  });
});

describe('FORGE_REFUSALS through readRefusal', () => {
  it('lands the pair refusal on the sweeping reserve', () => {
    const error = { detail: [{ loc: ['body', 'rate_reserve_sweeping_pct'], msg: 'below watching', type: 'rate_reserve_inverted' }] };
    expect(readRefusal(error, FORGE_REFUSALS))
      .toEqual({ ok: false, fields: { sweepingReservePct: 'below watching' }, form: null });
  });

  it('lands timeout and delay entries on their fields', () => {
    const error = { detail: [
      { loc: ['body', 'attempt_timeout_seconds'], msg: 'too small', type: 'value_error' },
      { loc: ['body', 'retry_delays_seconds'], msg: 'too many', type: 'value_error' },
    ] };
    expect(readRefusal(error, FORGE_REFUSALS))
      .toEqual({ ok: false, fields: { attemptTimeout: 'too small', retryDelays: 'too many' }, form: null });
  });

  it('lands a 422 api_base entry on the API base', () => {
    const error = { detail: [{ loc: ['body', 'api_base'], msg: 'not a URL', type: 'value_error' }] };
    expect(readRefusal(error, FORGE_REFUSALS)).toEqual({ ok: false, fields: { apiBase: 'not a URL' }, form: null });
  });

  it('lands a typed configuration diagnostic on the API base', () => {
    const error = { type: 'urn:blizzard:problem:config-field-invalid', detail: 'Invalid configuration.', errors: [{ loc: ['body', 'api_base'], msg: 'not a URL' }] };
    expect(readRefusal(error, FORGE_REFUSALS)).toEqual({ ok: false, fields: { apiBase: 'not a URL' }, form: null });
  });

  it('lands slug-taken on the slug and origin-taken on the API base', () => {
    expect(readRefusal({ type: 'urn:blizzard:problem:forge-slug-taken', detail: 'taken' }, FORGE_REFUSALS))
      .toEqual({ ok: false, fields: { slug: 'taken' }, form: null });
    expect(readRefusal({ type: 'urn:blizzard:problem:forge-origin-taken', detail: 'in use' }, FORGE_REFUSALS))
      .toEqual({ ok: false, fields: { apiBase: 'in use' }, form: null });
  });

  it('sends a revision conflict and a 5xx to the form line', () => {
    expect(readRefusal({ type: 'urn:blizzard:problem:forge-revision-conflict', detail: { message: 'changed since read' } }, FORGE_REFUSALS))
      .toEqual({ ok: false, fields: {}, form: 'changed since read' });
    expect(readRefusal({ detail: 'boom' }, FORGE_REFUSALS)).toMatchObject({ ok: false, fields: {}, form: expect.any(String) });
  });
});
