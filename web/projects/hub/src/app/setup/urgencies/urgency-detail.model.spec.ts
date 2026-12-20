import type { Urgency } from 'fleet/core';
import {
  canMakeDefault, defaultDestination, effectiveDefaultId, retireSnapshot, toRetireSnapshot, urgencyActions, urgencyCliCommand, urgencyDestinations, urgencyLifecycleVars, urgencyRecordVm,
} from './urgency-detail.model';

const urgency: Urgency = {
  id: 'u', slug: 'soon', name: 'Soon', color: 'red', emoji: '🔥', icon: null,
  retired: false, default: false, revision: 2, openChunks: 3, place: 0, createdAt: '', createdBy: 'operator',
  retireRefusal: null,
};

const TARGET = { hubUrl: 'https://hub.example.invalid', tenantId: 'ten_a' };
const AT = '--tenant ten_a --hub-url https://hub.example.invalid';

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
  it('names the CLI commands only for a phone with a record', () => {
    expect(urgencyCliCommand('desktop', urgency, TARGET)).toBeNull();
    expect(urgencyCliCommand('mobile', undefined, TARGET)).toBeNull();
    expect(urgencyCliCommand('mobile', urgency, TARGET)).toEqual([
      { label: 'Edit:', command: `winter hub urgency edit soon --name <name> ${AT}`, runnable: false, needs: [] },
      { label: 'Retire:', command: `winter hub urgency retire soon ${AT}`, runnable: true, needs: [] },
      { label: 'Set default:', command: `winter hub settings set default_urgency soon ${AT}`, runnable: true, needs: [] },
      { label: 'Move first:', command: `winter hub urgency position soon --first ${AT}`, runnable: true, needs: [] },
    ]);
    expect(urgencyCliCommand('mobile', { ...urgency, retired: true }, TARGET)?.map((hint) => hint.command)).toEqual([
      `winter hub urgency edit soon --name <name> ${AT}`, `winter hub urgency enable soon ${AT}`,
    ]);
  });
  it.each(['in_use', 'move_refused'] as const)('names a destination on the retire command when the hub answers %s', (refusal) => {
    expect(urgencyCliCommand('mobile', { ...urgency, retireRefusal: refusal }, TARGET)?.[1].command).toBe(`winter hub urgency retire soon --move-to <slug> ${AT}`);
  });
  it.each([null, 'is_default'] as const)('names no destination when the hub answers %s', (refusal) => {
    expect(urgencyCliCommand('mobile', { ...urgency, retireRefusal: refusal }, TARGET)?.[1].command).toBe(`winter hub urgency retire soon ${AT}`);
  });
});

describe('urgency lifecycle', () => {
  const other: Urgency = { ...urgency, id: 'o', slug: 'later', default: true };
  const plain: Urgency = { ...urgency, id: 'p', slug: 'plain', default: false };

  it('preselects the default destination, else none', () => {
    expect(defaultDestination([plain, other])).toBe('o');
    expect(defaultDestination([{ ...other, retired: true }, other])).toBe('o');
    expect(defaultDestination([{ ...other, retired: true }])).toBe('');
    expect(defaultDestination([plain])).toBe('');
    expect(defaultDestination([])).toBe('');
  });

  it('captures whether the hub asks for a destination, not the chunk count', () => {
    expect(toRetireSnapshot({ ...urgency, retireRefusal: 'in_use' })).toEqual({ key: 'u', revision: 2, openChunks: 3, needsDestination: true });
    expect(toRetireSnapshot({ ...urgency, retireRefusal: null })).toMatchObject({ needsDestination: false });
  });

  it('answers to the retire snapshot only while it names the shown record', () => {
    const snapshot = { key: 'u', revision: 1, openChunks: 0, needsDestination: false };
    expect(retireSnapshot(snapshot, 'u')).toBe(snapshot);
    expect(retireSnapshot(snapshot, 'other')).toBeNull();
    expect(retireSnapshot(snapshot, null)).toBeNull();
    expect(retireSnapshot(null, 'u')).toBeNull();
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
