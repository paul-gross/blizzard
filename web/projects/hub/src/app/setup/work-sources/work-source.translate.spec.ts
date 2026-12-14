import { workSourceSummary } from 'fleet/testing';
import { describe, expect, it } from 'vitest';

import { workSource } from './work-source.builders';
import { EMPTY_WORK_SOURCE_DRAFT, HELD_FOR_MESSAGE, TIMEOUT_MESSAGE, type WorkSourceDraft } from './work-source.domain';
import {
  fromWorkSourceSummary,
  toDraft,
  toCreateRequest,
  toEditBaseline,
  toEditRequest,
  WORK_SOURCE_REFUSALS,
} from './work-source.translate';

const DRAFT: WorkSourceDraft = {
  ...EMPTY_WORK_SOURCE_DRAFT,
  slug: 'winter',
  provider: 'github',
  locator: 'paul-gross/winter',
  forge: 'frg_github',
};

describe('fromWorkSourceSummary', () => {
  it('reads a served work source into the domain', () => {
    expect(
      fromWorkSourceSummary(
        workSourceSummary({ work_source_id: 'wsrc_w', slug: 'winter', forge_id: 'frg_github', credential_id: 'cred_w', revision: 2 }),
      ),
    ).toMatchObject({ id: 'wsrc_w', slug: 'winter', forgeId: 'frg_github', credentialId: 'cred_w', revision: 2, builtIn: false });
  });

  it('reads the built-in hub source, whose id and revision are null', () => {
    const hub = fromWorkSourceSummary(
      workSourceSummary({ name: 'hub', slug: null, work_source_id: null, revision: null, built_in: true }),
    );
    expect(hub).toMatchObject({ id: null, revision: null, slug: null, name: 'hub', builtIn: true });
  });

  it('reads the hold and timeout, a zero hold kept apart from an unset one', () => {
    expect(fromWorkSourceSummary(workSourceSummary({ held_for_seconds: 0, timeout_seconds: 2.5 }))).toMatchObject({
      heldForSeconds: 0,
      timeoutSeconds: 2.5,
    });
    expect(fromWorkSourceSummary(workSourceSummary())).toMatchObject({ heldForSeconds: null, timeoutSeconds: null });
  });
});

describe('toEditBaseline', () => {
  it('captures the id, revision, and a draft with the forge and credential as ids', () => {
    const baseline = toEditBaseline(workSource({ id: 'wsrc_w', revision: 4, forgeId: 'frg_github', credentialId: 'cred_w', locator: 'a/b' }));
    expect(baseline).toEqual({
      id: 'wsrc_w',
      revision: 4,
      draft: {
        slug: 'jira',
        name: 'jira',
        provider: 'jira',
        locator: 'a/b',
        forge: 'frg_github',
        credential: 'cred_w',
        annotate: false,
        heldForDefault: true,
        heldForSeconds: '',
        timeoutDefault: true,
        timeoutSeconds: '',
      },
    });
  });

  it('is none for a source with no id or revision', () => {
    expect(toEditBaseline(workSource({ id: null, revision: null }))).toBeNull();
  });

  it('opens blank where the source has no value', () => {
    expect(toDraft(workSource({ locator: null, forgeId: null, provider: null }))).toMatchObject({ locator: '', forge: '', provider: '' });
  });

  it('opens a stated hold and timeout as text off the default', () => {
    expect(toDraft(workSource({ heldForSeconds: 0, timeoutSeconds: 2.5 }))).toMatchObject({
      heldForDefault: false,
      heldForSeconds: '0',
      timeoutDefault: false,
      timeoutSeconds: '2.5',
    });
  });
});

describe('toCreateRequest', () => {
  it('trims, omits a blank name and credential, and always sends annotate', () => {
    expect(toCreateRequest({ ...DRAFT, slug: ' winter ', locator: ' paul-gross/winter ' })).toEqual({
      ok: true,
      request: {
        slug: 'winter',
        provider: 'github',
        locator: 'paul-gross/winter',
        forge: 'frg_github',
        annotate: false,
      },
    });
  });

  it('sends a stated name and credential and a checked annotate', () => {
    expect(toCreateRequest({ ...DRAFT, name: ' Winter ', credential: 'cred_w', annotate: true })).toMatchObject({
      request: { name: 'Winter', credential: 'cred_w', annotate: true },
    });
  });

  it('sends a stated hold and timeout, zero included, and refuses either out of bounds', () => {
    const stated = { ...DRAFT, heldForDefault: false, heldForSeconds: '0', timeoutDefault: false, timeoutSeconds: '2.5' };
    expect(toCreateRequest(stated)).toMatchObject({ request: { held_for_seconds: 0, timeout_seconds: 2.5 } });
    expect(toCreateRequest({ ...stated, heldForSeconds: '-1' })).toEqual({ ok: false, fields: { heldForSeconds: HELD_FOR_MESSAGE } });
    expect(toCreateRequest({ ...stated, timeoutSeconds: '0' })).toEqual({ ok: false, fields: { timeoutSeconds: TIMEOUT_MESSAGE } });
  });
});

describe('toEditRequest', () => {
  it('is sparse: only fields whose trimmed value changed', () => {
    expect(toEditRequest(DRAFT, { ...DRAFT })).toEqual({ ok: true, request: {} });
    expect(toEditRequest(DRAFT, { ...DRAFT, slug: ' winter ' })).toEqual({ ok: true, request: {} });
    expect(toEditRequest(DRAFT, { ...DRAFT, name: 'Winter' })).toEqual({ ok: true, request: { name: 'Winter' } });
    expect(toEditRequest(DRAFT, { ...DRAFT, forge: 'frg_ghe', credential: 'cred_e', annotate: true })).toEqual({
      ok: true,
      request: { forge: 'frg_ghe', credential: 'cred_e', annotate: true },
    });
  });

  it('sends null for a cleared text field and blank for a cleared choice', () => {
    const before = { ...DRAFT, name: 'Winter', credential: 'cred_w' };
    expect(toEditRequest(before, { ...before, name: '  ', credential: '' })).toEqual({
      ok: true,
      request: { name: null, credential: '' },
    });
  });

  it('sets a hold and timeout, sends null for a newly chosen default, and refuses text out of bounds', () => {
    const stated = { ...DRAFT, heldForDefault: false, heldForSeconds: '60', timeoutDefault: false, timeoutSeconds: '5' };
    expect(toEditRequest(DRAFT, stated)).toEqual({ ok: true, request: { held_for_seconds: 60, timeout_seconds: 5 } });
    expect(toEditRequest(stated, { ...stated, heldForSeconds: '060', timeoutSeconds: '5.0' })).toEqual({ ok: true, request: {} });
    expect(toEditRequest(stated, { ...stated, heldForSeconds: '0' })).toEqual({ ok: true, request: { held_for_seconds: 0 } });
    expect(toEditRequest(stated, { ...stated, heldForDefault: true, timeoutDefault: true })).toEqual({
      ok: true,
      request: { held_for_seconds: null, timeout_seconds: null },
    });
    expect(toEditRequest(stated, { ...stated, timeoutSeconds: 'x' })).toEqual({ ok: false, fields: { timeoutSeconds: TIMEOUT_MESSAGE } });
  });

  it('never carries the revision', () => {
    expect(JSON.stringify(toEditRequest(DRAFT, { ...DRAFT, name: 'x' }))).not.toContain('revision');
  });
});

describe('WORK_SOURCE_REFUSALS', () => {
  it('maps a body field to the draft field of the same name, and the deprecated secret to none', () => {
    expect(WORK_SOURCE_REFUSALS.field('locator')).toBe('locator');
    expect(WORK_SOURCE_REFUSALS.field('forge')).toBe('forge');
    expect(WORK_SOURCE_REFUSALS.field('held_for_seconds')).toBe('heldForSeconds');
    expect(WORK_SOURCE_REFUSALS.field('timeout_seconds')).toBe('timeoutSeconds');
    expect(WORK_SOURCE_REFUSALS.field('secret')).toBeNull();
  });

  it('sends a taken slug or locator to its field, and a revision conflict to none', () => {
    expect(WORK_SOURCE_REFUSALS.kinds['urn:blizzard:problem:work-source-slug-taken']).toBe('slug');
    expect(WORK_SOURCE_REFUSALS.kinds['urn:blizzard:problem:work-source-locator-taken']).toBe('locator');
    expect(Object.hasOwn(WORK_SOURCE_REFUSALS.kinds, 'urn:blizzard:problem:revision-conflict')).toBe(false);
  });
});
