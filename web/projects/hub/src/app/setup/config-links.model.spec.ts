import { describe, expect, it } from 'vitest';

import type { ConfigRecordVm } from './config-record-panel';
import {
  credentialLinks,
  factText,
  kindNoun,
  linkTabs,
  recordKindLabel,
  recordLink,
  recordRoute,
  recordTabs,
} from './config-links.model';

describe('recordKindLabel', () => {
  it('spaces the wire value', () => {
    expect(recordKindLabel('work_source')).toBe('work source');
    expect(recordKindLabel('secret')).toBe('secret');
  });
});

describe('recordRoute', () => {
  it('opens each kind on its own admin surface', () => {
    expect(recordRoute('work_source', 'winter')).toEqual(['/admin', 'work-sources', 'winter']);
    expect(recordRoute('repository', 'blizzard')).toEqual(['/admin', 'repositories', 'blizzard']);
    expect(recordRoute('forge', 'github')).toEqual(['/admin', 'forges', 'github']);
    expect(recordRoute('urgency', 'u_1')).toEqual(['/admin', 'urgencies', 'u_1']);
    expect(recordRoute('secret', 'gh')).toEqual(['/admin', 'secrets', 'gh']);
    expect(recordRoute('credential', 'cred_1')).toEqual(['/admin', 'credentials', 'cred_1']);
  });

  it('opens a scope, routine, or cadence on its gardening detail', () => {
    expect(recordRoute('scope', 'blizzard')).toEqual(['/gardening', 'scopes', 'blizzard']);
    expect(recordRoute('routine', 'nightly')).toEqual(['/gardening', 'routines', 'nightly']);
    expect(recordRoute('cadence', 'evening')).toEqual(['/gardening', 'cadences', 'evening']);
  });

  it('answers null for a kind the board has no surface for', () => {
    expect(recordRoute('graph', 'x')).toBeNull();
    expect(recordRoute('project_source_link', 'x')).toBeNull();
    expect(recordRoute('project_repository_link', 'x')).toBeNull();
  });
});

describe('recordLink', () => {
  it('labels and routes a reference', () => {
    expect(recordLink({ kind: 'repository', key: 'blizzard', label: null })).toEqual({
      kind: 'repository',
      recordKind: 'repository',
      key: 'blizzard',
      name: 'blizzard',
      route: ['/admin', 'repositories', 'blizzard'],
    });
  });
});

describe('recordLink by label', () => {
  it('shows a labelled reference by its label and routes it by its key', () => {
    expect(recordLink({ kind: 'repository', key: 'repo_1', label: 'blizzard' })).toEqual({
      kind: 'repository',
      recordKind: 'repository',
      key: 'repo_1',
      name: 'blizzard',
      route: ['/admin', 'repositories', 'repo_1'],
    });
  });

  it('shows a work source by its current slug and routes it by its id', () => {
    expect(recordLink({ kind: 'work_source', key: 'wsrc_1', label: 'jira' })).toEqual({
      kind: 'work source',
      recordKind: 'work_source',
      key: 'wsrc_1',
      name: 'jira',
      route: ['/admin', 'work-sources', 'wsrc_1'],
    });
  });
});

describe('credentialLinks', () => {
  it('links a named credential by its slug, and nothing for none', () => {
    expect(credentialLinks('cred_1', 'gh-main')).toEqual([{ kind: 'credential', recordKind: 'credential', key: 'cred_1', name: 'gh-main', route: ['/admin', 'credentials', 'cred_1'] }]);
    expect(credentialLinks(null, null)).toEqual([]);
  });
});

describe('factText', () => {
  it('renders an unset value as a dash', () => {
    expect(factText(null)).toBe('—');
    expect(factText(undefined)).toBe('—');
    expect(factText('')).toBe('—');
    expect(factText('github')).toBe('github');
  });
});

describe('kindNoun', () => {
  it('keeps one, and pluralizes many, including a -y kind', () => {
    expect(kindNoun('forge', 1)).toBe('forge');
    expect(kindNoun('work source', 2)).toBe('work sources');
    expect(kindNoun('repository', 3)).toBe('repositories');
    expect(kindNoun('repository', 0)).toBe('repositories');
  });
});

describe('linkTabs', () => {
  const forge = recordLink({ kind: 'forge', key: 'frg_1', label: 'github' });
  const repoA = recordLink({ kind: 'repository', key: 'repo_a', label: 'core' });
  const repoB = recordLink({ kind: 'repository', key: 'repo_b', label: 'web' });

  it('splits the links into one tab per kind, in first-seen order, labelled by count', () => {
    const tabs = linkTabs({ links: [repoA, forge, repoB], emptyText: 'None.' }, {});
    expect(tabs.map((tab) => [tab.id, tab.label, tab.links.map((link) => link.name)])).toEqual([
      ['linked-repository', 'Linked repositories', ['core', 'web']],
      ['linked-forge', 'Linked forge', ['github']],
    ]);
  });

  it('gives each link its typed card, name-only while the catalogue is unresolved', () => {
    const [tab] = linkTabs({ links: [forge], emptyText: 'None.' }, {});
    expect(tab.links[0].card).toMatchObject({ name: 'github', route: ['/admin', 'forges', 'frg_1'] });
  });

  it('holds the empty copy in one tab when nothing links, and no tabs without a link group', () => {
    expect(linkTabs({ links: [], emptyText: 'Nothing refers to this.' }, {})).toEqual([
      { id: 'linked', label: 'Linked records', links: [], emptyText: 'Nothing refers to this.' },
    ]);
    expect(linkTabs(null, {})).toEqual([]);
  });
});

describe('recordTabs', () => {
  const record: ConfigRecordVm = {
    name: 'blizzard', badges: [], facts: [], revision: 1, note: null, links: null, hasHistory: true,
  };
  const values = (tabs: readonly { value: string }[]) => tabs.map((tab) => tab.value);

  it('lists Overview, each linked kind with its count, then Revisions', () => {
    const links = linkTabs({ links: [recordLink({ kind: 'forge', key: 'frg_1', label: 'github' })], emptyText: '' }, {});
    const tabs = recordTabs(record, links, 'admin-x');
    expect(values(tabs)).toEqual(['overview', 'linked-forge', 'revisions']);
    expect(tabs[1]).toEqual({ value: 'linked-forge', label: 'Linked forge', count: 1, testid: 'admin-x-tab-linked-forge' });
  });

  it('drops Revisions for a record without history', () => {
    expect(values(recordTabs({ ...record, hasHistory: false }, [], 'admin-x'))).toEqual(['overview']);
  });

  it('shows only a locked record\'s prose tabs after Overview', () => {
    const locked: ConfigRecordVm = {
      ...record,
      locked: { reason: 'Fixed.', tabs: [{ id: 'revisions', label: 'Revisions', prose: 'None.' }] },
    };
    const links = linkTabs({ links: [recordLink({ kind: 'forge', key: 'frg_1', label: 'github' })], emptyText: '' }, {});
    const tabs = recordTabs(locked, links, 'admin-x');
    expect(tabs).toEqual([
      { value: 'overview', label: 'Overview', testid: 'admin-x-tab-overview' },
      { value: 'revisions', label: 'Revisions', testid: 'admin-x-tab-revisions' },
    ]);
  });
});
