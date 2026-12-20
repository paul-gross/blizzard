import { describe, expect, it } from 'vitest';

import { inspectHintsOf } from './chunk-inspect.model';

const command = (chunkId: string) => ({ label: 'Read it', command: `winter hub chunk get ${chunkId}`, runnable: true, needs: [] });

describe('inspectHintsOf', () => {
  it('offers the daemon\'s command only while the read of a named chunk has failed', () => {
    expect(inspectHintsOf('error', 'ch_1', command)).toEqual([command('ch_1')]);
    expect(inspectHintsOf('ready', 'ch_1', command)).toBeNull();
    expect(inspectHintsOf('error', null, command)).toBeNull();
    expect(inspectHintsOf('error', 'ch_1', undefined)).toBeNull();
  });
});
