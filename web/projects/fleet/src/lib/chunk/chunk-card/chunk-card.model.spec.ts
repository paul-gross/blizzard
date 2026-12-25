import { workItemEntry, workRefView } from 'fleet/testing';
import { describe, expect, it } from 'vitest';

import { cardShowsStatus, finishedWord, foldTitles, landingCountLabel, partlyLanded, stepLabel, workLines, workLinesFailure } from './chunk-card.model';

const item = (fields: { title?: string; label?: string; body?: string; web_url?: string }) =>
  workItemEntry({ source: 'hub', ref: '1', fetched_at: 't', label: null, title: null, body: null, web_url: null, ...fields });

describe('workLines', () => {
  const at = (ref: string, fields: { title?: string; label?: string; web_url?: string } = {}) => workItemEntry({ ...item(fields), ref });

  it('pairs each labeled pointer with its own item, matched by source and ref rather than position', () => {
    const refs = [
      workRefView({ source: 'hub', ref: '1', label: 'hub#1', web_url: 'https://example.test/1' }),
      workRefView({ source: 'hub', ref: '2', label: 'hub#2', web_url: null }),
    ];
    const view = { items: [at('2', { title: 'Second', web_url: 'https://example.test/2' }), at('1', { title: 'First' })] };
    expect(workLines(refs, view)).toEqual([
      { label: 'hub#1', title: 'First', url: 'https://example.test/1' },
      { label: 'hub#2', title: 'Second', url: 'https://example.test/2' },
    ]);
  });

  it("leaves a read item's missing title null rather than repeating the label it sits under", () => {
    const view = { items: [at('1', { label: 'hub#1' })] };
    expect(workLines([workRefView({ source: 'hub', ref: '1', label: 'hub#1', web_url: null })], view)).toEqual([{ label: 'hub#1', title: null, url: null }]);
  });

  it('holds every title null while the items are unread', () => {
    expect(workLines([workRefView({ source: 'hub', ref: '1', label: 'hub#1', web_url: null })], undefined)).toEqual([{ label: 'hub#1', title: null, url: null }]);
  });

  it('holds an empty line for an unlabeled pointer until read, then names its item by title', () => {
    const refs = [workRefView({ source: 'hub', ref: '9', label: null, web_url: null })];
    expect(workLines(refs, undefined)).toEqual([{ label: null, title: null, url: null }]);
    expect(workLines(refs, { items: [at('9', { title: 'Orphan' })] })).toEqual([{ label: null, title: 'Orphan', url: null }]);
  });

  it('drops an unlabeled pointer whose item has nothing to name it by, and names an item read under no pointer', () => {
    const view = { items: [at('9', {}), at('5', { title: 'Unpointed' })] };
    expect(workLines([workRefView({ source: 'hub', ref: '9', label: null, web_url: null })], view)).toEqual([{ label: null, title: 'Unpointed', url: null }]);
  });
});

describe('workLines failures', () => {
  const ref = (n: string, label: string | null = `hub#${n}`) => workRefView({ source: 'hub', ref: n, label, web_url: null });

  it('fails every pointer a failed read covers, labeled or not', () => {
    expect(workLines([ref('1'), ref('2', null)], { items: [], failure: 'hub down' })).toEqual([
      { label: 'hub#1', title: null, url: null, failure: 'hub down' },
      { label: null, title: null, url: null, failure: 'hub down' },
    ]);
  });

  it("fails only the line whose own item carries an error, keeping an unlabeled one", () => {
    const view = {
      items: [
        { ...item({ title: 'Read' }), ref: '1' },
        { ...item({}), ref: '2', error: 'forge said no' },
      ],
    };

    expect(workLines([ref('1'), ref('2', null)], view)).toEqual([
      { label: 'hub#1', title: 'Read', url: null },
      { label: null, title: null, url: null, failure: 'forge said no' },
    ]);
  });

  it('joins the distinct failure messages, or answers null where nothing failed', () => {
    const line = (failure?: string) => ({ label: null, title: null, failure });

    expect(workLinesFailure([line('a'), line('a'), line('b'), line()])).toBe('a\nb');
    expect(workLinesFailure([line()])).toBeNull();
  });
});

describe('foldTitles', () => {
  const titles = (n: number) => Array.from({ length: n }, (_, i) => `t${i}`);

  it('shows up to three titles unfolded', () => {
    expect(foldTitles(titles(3), false)).toEqual({ shown: titles(3), hidden: 0 });
  });

  it('folds four or more to the first two', () => {
    expect(foldTitles(titles(4), false)).toEqual({ shown: titles(2), hidden: 2 });
    expect(foldTitles(titles(10), false).hidden).toBe(8);
  });

  it('shows every title once opened', () => {
    expect(foldTitles(titles(10), true)).toEqual({ shown: titles(10), hidden: 0 });
  });
});

describe('cardShowsStatus', () => {
  it("leaves a lane's namesake status unsaid, and delivering, which the hub's own step already names", () => {
    for (const status of ['running', 'ready', 'not_ready', 'needs_human', 'delivering'] as const) {
      expect(cardShowsStatus(status)).toBe(false);
    }
  });

  it('names a status that says more than its lane', () => {
    for (const status of ['paused', 'waiting_on_human'] as const) {
      expect(cardShowsStatus(status)).toBe(true);
    }
  });
});

describe('stepLabel', () => {
  it("reads the node's name, or stopped for a stopped chunk", () => {
    expect(stepLabel('running', 'build')).toBe('build');
    expect(stepLabel('stopped', 'deliver')).toBe('stopped');
    expect(stepLabel('done', 'deliver')).toBe('deliver');
  });
});

describe('finishedWord', () => {
  it('names a stopped chunk Stopped and every other finish Completed', () => {
    expect(finishedWord('stopped')).toBe('Stopped');
    expect(finishedWord('done')).toBe('Completed');
  });
});

describe('partlyLanded', () => {
  it('counts a chunk with some but not all of its repos landed, and nothing for none or all', () => {
    expect(partlyLanded(2, 3)).toEqual({ landed: 2, total: 3 });
    expect([partlyLanded(0, 3), partlyLanded(3, 3), partlyLanded(0, 0)]).toEqual([null, null, null]);
    expect(landingCountLabel({ landed: 2, total: 3 })).toBe('landed 2 of 3');
  });
});
