import { tabCount } from '../core/tab-count';
import { linkedTabCount, liveUrgencyCount } from './setup-shell.model';

describe('tabCount', () => {
  it('counts every record, or only those the lensed project links', () => {
    const records = [{ name: 'hub' }, { name: 'jira' }, { name: 'gh' }];
    expect(tabCount(records)).toBe(3);
    expect(linkedTabCount(records, (record) => record.name, new Set(['jira', 'hub']))).toBe(2);
    expect(linkedTabCount(records, (record) => record.name, new Set())).toBe(0);
  });

  it('shows no count before the read answers', () => {
    expect(tabCount(undefined)).toBeNull();
    expect(linkedTabCount(undefined, (record: { name: string }) => record.name, new Set(['jira']))).toBeNull();
  });
});

describe('liveUrgencyCount', () => {
  it('counts only live urgencies and waits for the read', () => {
    expect(liveUrgencyCount(undefined)).toBeNull();
    expect(liveUrgencyCount([])).toBe(0);
    expect(liveUrgencyCount([{ retired: true }, { retired: false }, { retired: false }])).toBe(2);
  });
});
