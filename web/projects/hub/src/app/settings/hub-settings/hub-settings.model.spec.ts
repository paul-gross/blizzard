import { changesOf, revisionsOf } from './hub-settings.model';
import type { HubSettingsChange } from './hub-settings.domain';

const diff = [{ field: 'sweep', old: 60, new: 75, old_label: null, new_label: null }];
const change: HubSettingsChange = { id: 4, revision: 2, op: 'edit', door: 'api', actor: 'a', recorded_at: '2026-01-01', apply_id: null, diff };

it('flattens history pages into one list of changes', () => {
  expect(changesOf(undefined)).toEqual([]);
  expect(changesOf([{ changes: [change] }, { changes: [{ ...change, id: 3, revision: 1 }] }]).map((c) => c.revision)).toEqual([2, 1]);
});

it('maps each change to a revision row listing every setting it changed', () => {
  expect(revisionsOf([change])).toEqual([
    { id: 4, revision: 2, op: 'edit', fields: '', at: '2026-01-01', actor: 'a', door: 'api', applyId: null, created: false,
      changes: [{ field: 'sweep', old: '60', new: '75' }] },
  ]);
});

it('marks a seed or create revision as created', () => {
  expect(revisionsOf([{ ...change, op: 'seed' }])[0].created).toBe(true);
  expect(revisionsOf([{ ...change, op: 'create' }])[0].created).toBe(true);
});

it('renders unknown vocabulary as its raw spelling', () => {
  const odd: HubSettingsChange = { ...change, op: { kind: 'unknown', raw: 'replace' }, door: { kind: 'unknown', raw: 'console' } };
  expect(revisionsOf([odd])[0]).toMatchObject({ op: 'replace', door: 'console' });
});

it('qualifies same-titled settings by their group so each row names one setting', () => {
  const both: HubSettingsChange = {
    ...change,
    diff: [
      { field: 'egress.sweep_seconds', old: 60, new: 75, old_label: null, new_label: null },
      { field: 'tracing.sweep_seconds', old: 60, new: 75, old_label: null, new_label: null },
    ],
  };
  const labels = revisionsOf([both])[0].changes!.map((c) => c.field);
  expect(labels).toEqual(['Analytics export · Export interval', 'Trace export · Export interval']);
  expect(new Set(labels).size).toBe(labels.length);
});
