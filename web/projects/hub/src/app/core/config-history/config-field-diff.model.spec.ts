import { describe, expect, it } from 'vitest';

import { fieldDiffRows, formatDiffValue } from './config-field-diff.model';

describe('formatDiffValue', () => {
  it('renders unset as a dash, strings as they are, anything else as JSON', () => {
    expect(formatDiffValue(null)).toBe('—');
    expect(formatDiffValue(undefined)).toBe('—');
    expect(formatDiffValue('main')).toBe('main');
    expect(formatDiffValue(true)).toBe('true');
    expect(formatDiffValue(3)).toBe('3');
    expect(formatDiffValue(['a'])).toBe('["a"]');
  });
});

describe('fieldDiffRows', () => {
  it('maps each field change', () => {
    expect(fieldDiffRows([{ field: 'base_branch', old: 'master', new: 'main', old_label: null, new_label: null }, { field: 'web_base', old: null, new: 'x', old_label: null, new_label: null }])).toEqual([
      { field: 'base_branch', old: 'master', new: 'main' },
      { field: 'web_base', old: '—', new: 'x' },
    ]);
  });

  it('shows the current forge labels without losing the stored ids', () => {
    expect(fieldDiffRows([{ field: 'forge', old: 'frg_old', new: 'frg_new', old_label: 'old · Old forge', new_label: 'new · New forge' }])).toEqual([
      { field: 'forge', old: 'old · Old forge', new: 'new · New forge' },
    ]);
  });
});

it('prefers explicit labels, then catalogue names, then raw or unset values', () => {
  expect(fieldDiffRows([
    { field: 'forge', old: 'f1', new: 'f2', old_label: 'Explicit', new_label: null },
    { field: 'other', old: null, new: 'unknown', old_label: null, new_label: null },
  ], new Map([['f1', 'Ignored'], ['f2', 'Catalogue']]))).toEqual([
    { field: 'forge', old: 'Explicit', new: 'Catalogue' },
    { field: 'other', old: '—', new: 'unknown' },
  ]);
});
