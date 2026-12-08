import type { Urgency } from 'fleet/core';
import { toDraft as urgencyFormValues } from './urgency.translate';
import {
  canMakeDefault, defaultDestination, effectiveDefaultId, retireSnapshot, toRetireSnapshot, urgencyActions, urgencyCliCommand, urgencyDestinations, urgencyLifecycleVars, urgencyRecordVm,
} from './urgency-detail.model';

const urgency: Urgency = {
  id: 'u', slug: 'soon', name: 'Soon', color: 'red', emoji: '🔥', icon: null,
  retired: false, default: false, revision: 2, openChunks: 3, place: 0, createdAt: '', createdBy: 'operator',
  retireRefusal: null,
};
const image = { ...urgency, emoji: null, icon: { digest: 'abc', mediaType: 'image/png' } };

describe('urgency detail model', () => {
  it('maps a record and its default, retired and count facts', () => {
    expect(urgencyRecordVm(undefined)).toBeNull();
    expect(urgencyRecordVm({ ...urgency, default: true, retired: true })).toMatchObject({
      name: 'Soon', revision: 2, note: 'Retired', hasHistory: true,
      facts: [{ label: 'Slug', value: 'soon' }, { label: 'Color', value: 'red' },
        { label: 'Open chunks', value: '3' }, { label: 'Default', value: 'Yes' }],
    });
    expect(urgencyRecordVm(urgency)?.note).toBeNull();
    expect(urgencyRecordVm(urgency)?.facts[3].value).toBe('No');
  });
  it('waits for an authenticated image and preserves the chosen mark', () => {
    expect(urgencyFormValues(undefined, null)).toBeNull();
    expect(urgencyFormValues(image, undefined)).toBeNull();
    expect(urgencyFormValues(image, 'data:image/png;base64,YQ==')?.['mark']).toBe('data:image/png;base64,YQ==');
    expect(urgencyFormValues(urgency, null)?.['mark']).toBe('🔥');
    expect(urgencyFormValues({ ...urgency, emoji: null }, null)?.['mark']).toBe('');
  });
  it('gates actions by viewport, permission and image readiness, and withholds Retire only on the hub\'s refusal', () => {
    const draft = { slug: '', name: '', color: '', mark: '' };
    expect(urgencyActions('mobile', true, urgency, draft)).toBeNull();
    expect(urgencyActions('desktop', false, urgency, draft)).toBeNull();
    expect(urgencyActions('desktop', true, undefined, draft)).toBeNull();
    expect(urgencyActions('desktop', true, { ...urgency, retireRefusal: 'move_refused' }, null))
      .toMatchObject({ edit: false, lifecycle: 'retire', retireBlocked: 'Moving open chunks requires chunk control.' });
    expect(urgencyActions('desktop', true, { ...urgency, retireRefusal: 'is_default' }, draft))
      .toMatchObject({ edit: true, retireBlocked: 'Choose another default before retiring this urgency.' });
    expect(urgencyActions('desktop', true, { ...urgency, retireRefusal: 'in_use' }, draft)?.retireBlocked).toBeNull();
    expect(urgencyActions('desktop', true, { ...urgency, retired: true, openChunks: 0 }, draft)).toMatchObject({ edit: true, lifecycle: 'enable', retireBlocked: null });
    expect(urgencyActions('desktop', true, { ...urgency, retireRefusal: { kind: 'unknown', raw: 'frozen' } }, draft)?.retireBlocked).toBe('Refused (frozen)');
  });
  it('follows the hub\'s refusal over the default and open-chunk facts', () => {
    expect(urgencyActions('desktop', true, { ...urgency, default: true, retireRefusal: null }, null)?.retireBlocked).toBeNull();
    expect(urgencyActions('desktop', true, { ...urgency, default: false, openChunks: 0, retireRefusal: 'is_default' }, null)?.retireBlocked)
      .toBe('Choose another default before retiring this urgency.');
  });
  it('offers only other live destinations in their original order', () => {
    const other = { ...urgency, id: 'other' };
    const retired = { ...urgency, id: 'retired', retired: true };
    expect(urgencyDestinations([urgency, retired, other], 'u')).toEqual([other]);
    expect(urgencyDestinations([urgency, retired, other], undefined)).toEqual([urgency, other]);
  });
  it('names the CLI edit command only for a phone with a record', () => {
    expect(urgencyCliCommand('desktop', urgency)).toBeNull();
    expect(urgencyCliCommand('mobile', undefined)).toBeNull();
    expect(urgencyCliCommand('mobile', urgency)).toBe('blizzard hub urgency edit soon');
  });
});

describe('urgency lifecycle', () => {
  const other: Urgency = { ...urgency, id: 'o', slug: 'later', default: true };
  const plain: Urgency = { ...urgency, id: 'p', slug: 'plain', default: false };

  it('preselects the default destination, else none', () => {
    expect(defaultDestination([plain, other])).toBe('o');
    expect(defaultDestination([plain])).toBe('');
    expect(defaultDestination([])).toBe('');
  });

  it('captures whether the hub asks for a destination, not the chunk count', () => {
    expect(toRetireSnapshot({ ...urgency, retireRefusal: 'in_use' })).toEqual({ key: 'u', revision: 2, openChunks: 3, needsDestination: true });
    expect(toRetireSnapshot({ ...urgency, retireRefusal: null })).toMatchObject({ needsDestination: false });
  });

  it('answers to the retire snapshot only while the dialog is open', () => {
    const snapshot = { key: 'u', revision: 1, openChunks: 0, needsDestination: false };
    expect(retireSnapshot(true, snapshot)).toBe(snapshot);
    expect(retireSnapshot(true, null)).toBeNull();
    expect(retireSnapshot(false, snapshot)).toBeNull();
  });

  it('enables against the record revision without moving chunks', () => {
    expect(urgencyLifecycleVars(urgency, null, false, '')).toEqual({ key: 'u', revision: 2, retired: false });
  });

  it('sends a chosen destination when the snapshot asks for one, leaving the hub to judge it', () => {
    const asks = { key: 'u', revision: 1, openChunks: 3, needsDestination: true };
    expect(urgencyLifecycleVars(urgency, asks, true, 'o')).toEqual({ key: 'u', revision: 1, retired: true, moveTo: 'o' });
    expect(urgencyLifecycleVars(urgency, asks, true, 'x')).toEqual({ key: 'u', revision: 1, retired: true, moveTo: 'x' });
    expect(urgencyLifecycleVars(urgency, asks, true, '')).toBeNull();
  });

  it('prefers the snapshot revision, and refuses a snapshot of another record', () => {
    expect(urgencyLifecycleVars(urgency, { key: 'u', revision: 1, openChunks: 3, needsDestination: false }, true, 'o'))
      .toEqual({ key: 'u', revision: 1, retired: true });
    expect(urgencyLifecycleVars(urgency, { key: 'z', revision: 1, openChunks: 0, needsDestination: false }, false, '')).toBeNull();
  });
});

describe('urgency default action', () => {
  it('follows the newest pending default change over the settings default', () => {
    expect(effectiveDefaultId([], 'a')).toBe('a');
    expect(effectiveDefaultId([{ key: 'b' }, { key: 'c' }], 'a')).toBe('c');
    expect(effectiveDefaultId([], undefined)).toBeNull();
  });

  it('offers Make default to an editor off mobile on a live, non-default urgency', () => {
    expect(canMakeDefault('desktop', true, urgency, 'other')).toBe(true);
    expect(canMakeDefault('desktop', true, urgency, 'u')).toBe(false);
    expect(canMakeDefault('desktop', true, { ...urgency, retired: true }, 'other')).toBe(false);
    expect(canMakeDefault('desktop', false, urgency, 'other')).toBe(false);
    expect(canMakeDefault('mobile', true, urgency, 'other')).toBe(false);
    expect(canMakeDefault('desktop', true, undefined, 'other')).toBe(false);
  });
});
