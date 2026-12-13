import { lifecycleTone } from '../../core/lifecycle-tone';
import { defaultChoiceOf } from '../config-field-tree.model';
import { forge, forgeRecord } from './forge.builders';
import { budgetFacts, FORGE_FIELD_VIEWS, forgeOptions, forgeRecordVm, forgeRows } from './forges.model';

const GITHUB = forge();
const GITLAB = forge({ id: 'frg_2', slug: 'gitlab', kind: 'gitlab', name: 'GitLab' });
const RETIRED = forge({ id: 'frg_3', slug: 'old', retired: true });

describe('forge Setup models', () => {
  it('filters lifecycle and shows slug, name and kind', () => {
    const rows = [forge(), forge({ id: 'frg_3', slug: 'old', retired: true })];
    expect(forgeRows(rows, 'active')).toMatchObject([
      { key: 'frg_1', title: 'github', sub: ['GitHub', 'github', 'https://api.github.com'] },
    ]);
    expect(forgeRows(rows, 'retired')[0].badges).toEqual([{ label: 'retired', tone: lifecycleTone(true) }]);
  });

  it('draws kind on create only, then the call timeout and retry delays naming their defaults', () => {
    expect(FORGE_FIELD_VIEWS.map((field) => [field.key, field.label])).toEqual([
      ['slug', 'Slug'], ['name', 'Name'], ['kind', 'Kind'], ['apiBase', 'API base'], ['webBase', 'Web base'],
      ['watchingReservePct', 'Watching reserve (%)'], ['sweepingReservePct', 'Sweeping reserve (%)'],
      ['attemptTimeout', 'Attempt timeout, seconds (blank: 30)'],
      ['retryDelays', 'Retry delays, seconds (blank: 1, 3; none: no retry)'],
    ]);
    expect(FORGE_FIELD_VIEWS.filter((field) => field.createOnly).map((field) => field.key)).toEqual(['kind']);
  });

  it('lists only enabled forges, matching a source provider when requested', () => {
    expect(forgeOptions([GITHUB, GITLAB, RETIRED]).map((option) => option.value)).toEqual(['frg_1', 'frg_2']);
    expect(forgeOptions([GITHUB, GITLAB, RETIRED], 'github')).toEqual([{ value: 'frg_1', label: 'github · GitHub', kind: 'github' }]);
  });

  it('links both kinds of referring records by id and shows the effective web origin', () => {
    const vm = forgeRecordVm(forgeRecord({
      repositories: [{ key: 'repo_1', label: 'blizzard' }],
      workSources: [{ key: 'wsrc_1', label: 'issues' }],
    }))!;
    expect(vm.facts.find((fact) => fact.label === 'Web origin')?.value).toBe('https://github.com');
    expect(vm.links?.links).toEqual([
      { kind: 'repository', recordKind: 'repository', key: 'repo_1', name: 'blizzard', route: ['/setup', 'repositories', 'repo_1'] },
      { kind: 'work source', recordKind: 'work_source', key: 'wsrc_1', name: 'issues', route: ['/setup', 'work-sources', 'wsrc_1'] },
    ]);
  });

  it('offers each reserve its own default and reads each side of the record', () => {
    expect(FORGE_FIELD_VIEWS.map((field) => defaultChoiceOf(field)?.key).filter(Boolean)).toEqual([
      'watchingReserveDefault', 'sweepingReserveDefault',
    ]);
    const facts = forgeRecordVm(forgeRecord({ sweepingReservePct: 60 }))!.facts.map((fact) => [fact.label, fact.value]);
    expect(facts).toContainEqual(['Watching reserve', 'default']);
    expect(facts).toContainEqual(['Sweeping reserve', '60%']);
  });

  it.each([
    [null, '1, 3 s (default)'],
    [[], 'none'],
    [[2, 5], '2, 5 s'],
  ])('reads retry delays %j as %s', (retryDelaysSeconds, shown) => {
    const facts = forgeRecordVm(forgeRecord({ retryDelaysSeconds }))!.facts.map((fact) => [fact.label, fact.value]);
    expect(facts).toContainEqual(['Retry delays', shown]);
  });

  it('shows the capabilities it offers and one fact per budget reading', () => {
    const detail = forgeRecord({
      offered: ['checks', 'merge'],
      budgets: [
        { bucket: 'core', secretName: 'gh', remaining: 4000, limit: 5000, reset: new Date(2026, 10, 1, 12, 0, 0).toISOString() },
        { bucket: 'graphql', secretName: null, remaining: 10, limit: 100, reset: new Date(2026, 10, 1, 13, 0, 0).toISOString() },
      ],
    });
    const facts = forgeRecordVm(detail)!.facts.map((fact) => [fact.label, fact.value]);
    expect(facts).toContainEqual(['Capabilities', 'checks, merge']);
    expect(facts).toContainEqual(['Budget core · gh', '4000/5000 remaining, resets 2026/11/01 12:00:00']);
    expect(facts).toContainEqual(['Budget graphql', '10/100 remaining, resets 2026/11/01 13:00:00']);
  });

  it('reads none for no capabilities and no reading yet for no budgets', () => {
    const facts = forgeRecordVm(forgeRecord())!.facts.map((fact) => [fact.label, fact.value]);
    expect(facts).toContainEqual(['Capabilities', 'none']);
    expect(budgetFacts([])).toEqual([{ label: 'Budgets', value: 'no reading yet' }]);
  });

  it('shows an unparseable budget reset verbatim', () => {
    expect(budgetFacts([{ bucket: 'core', secretName: null, remaining: 1, limit: 2, reset: 'bad reset' }])[0].value)
      .toBe('1/2 remaining, resets bad reset');
  });
});
