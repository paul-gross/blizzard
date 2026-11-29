import { describe, expect, it } from 'vitest';

import { EMPTY_CADENCE_DRAFT } from './cadence.domain';

describe('EMPTY_CADENCE_DRAFT', () => {
  it('states nothing: every field blank, the anchor unstated', () => {
    expect(EMPTY_CADENCE_DRAFT).toEqual({ slug: '', name: '', cron: '', zone: '', spacing: '', anchor: 'unstated' });
  });
});
