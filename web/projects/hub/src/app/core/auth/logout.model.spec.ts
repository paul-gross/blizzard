import { describe, expect, it } from 'vitest';

import { logoutErrorText } from './logout.model';

describe('logoutErrorText', () => {
  it('is null without an error', () => {
    expect(logoutErrorText(null)).toBeNull();
    expect(logoutErrorText(undefined)).toBeNull();
  });

  it("reads the failure's own detail through errorMessage, falling back to a generic line", () => {
    expect(logoutErrorText({ detail: 'session store down' })).toBe(
      'session store down',
    );
    expect(logoutErrorText(new Error('network'))).toBe('Log out failed');
  });
});
