import { refusalLine } from './outcome';

interface Draft {
  first: string;
  second: string;
  third: string;
}

const refused = (fields: Partial<Record<keyof Draft, string | undefined>>, form: string | null = null) =>
  ({ ok: false, fields, form }) as const;

describe('refusalLine', () => {
  it('reads the form message ahead of any field message', () => {
    expect(refusalLine<Draft>(refused({ first: 'on first' }, 'on the form'), 'fallback')).toBe('on the form');
  });
  it('reads the first field message, in enumeration order, with no form message', () => {
    expect(refusalLine<Draft>(refused({ second: 'on second', first: 'on first' }), 'fallback')).toBe('on second');
  });
  it('passes over a sparse or undefined entry to a later message', () => {
    expect(refusalLine<Draft>(refused({ third: 'on third' }), 'fallback')).toBe('on third');
    expect(refusalLine<Draft>(refused({ first: undefined, second: 'on second' }), 'fallback')).toBe('on second');
  });
  it('answers an empty form or field message as it stands', () => {
    expect(refusalLine<Draft>(refused({ first: 'on first' }, ''), 'fallback')).toBe('');
    expect(refusalLine<Draft>(refused({ first: '', second: 'on second' }), 'fallback')).toBe('');
  });
  it('answers the fallback when no message is available', () => {
    expect(refusalLine<Draft>(refused({}), 'fallback')).toBe('fallback');
    expect(refusalLine<Draft>(refused({ first: undefined }), 'fallback')).toBe('fallback');
  });
});
