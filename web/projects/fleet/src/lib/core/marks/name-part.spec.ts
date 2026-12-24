import { namePart, namePartsText } from './name-part';

describe('name parts', () => {
  it('names an owner by its id, and is plain text without one', () => {
    expect(namePart('node', 'nd_1', 'build')).toEqual({ text: 'build', of: { owner: 'node', id: 'nd_1' } });
    expect(namePart('node', null, 'build')).toEqual({ text: 'build' });
    expect(namePart('node', '', '—')).toEqual({ text: '—' });
  });

  it('reads as the whole line in words', () => {
    expect(namePartsText([namePart('graph', 'gr_1', 'adv-dwf'), { text: '/' }, namePart('node', 'nd_1', 'build')])).toBe('adv-dwf/build');
    expect(namePartsText([])).toBe('');
  });
});
