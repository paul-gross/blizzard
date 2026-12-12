import { validationDiagnostics } from './validation.translate';

describe('validationDiagnostics', () => {
  it('selects typed errors rather than detail, and ignores extensions on other problems', () => {
    const detail = [{ loc: ['body', 'other'], msg: 'detail' }];
    const errors = [{ loc: ['body', 'name'], msg: 'required' }];
    expect(validationDiagnostics({ type: 'urn:blizzard:problem:config-field-invalid', detail, errors })).toEqual({ entries: errors, fromExtension: true });
    expect(validationDiagnostics({ type: 'urn:other', detail, errors })).toEqual({ entries: detail, fromExtension: false });
  });

  it('rejects empty and malformed lists and normalizes missing locations', () => {
    expect(validationDiagnostics({ detail: [] }).entries).toBeNull();
    expect(validationDiagnostics({ detail: [{ msg: 'ok' }, {}] }).entries).toBeNull();
    expect(validationDiagnostics({ detail: [{ msg: '' }] }).entries).toEqual([{ loc: [], msg: '' }]);
  });
});
