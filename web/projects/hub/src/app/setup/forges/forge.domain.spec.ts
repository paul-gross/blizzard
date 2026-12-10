import { describe, expect, it } from 'vitest';

import { forgeChoice } from './forge.builders';
import { liveForges } from './forge.domain';

describe('liveForges', () => {
  it('drops retired forges', () => {
    expect(liveForges([forgeChoice(), forgeChoice({ id: 'frg_old', retired: true })]).map((f) => f.id)).toEqual(['frg_github']);
  });
});
