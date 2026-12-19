import { readSeconds } from './seconds.domain';

describe('readSeconds', () => {
  it.each([
    ['0', 0],
    ['30', 30],
    ['2.5', 2.5],
    ['.5', 0.5],
    ['5.', 5],
    ['1e1', 10],
    ['1E+1', 10],
    ['5e-1', 0.5],
    ['+3', 3],
    ['-3', -3],
  ])('reads %s', (text, seconds) => {
    expect(readSeconds(text)).toBe(seconds);
  });

  it.each([
    ['blank', ''],
    ['a lone dot', '.'],
    ['a lone sign', '-'],
    ['a bare exponent', 'e1'],
    ['surrounding space', ' 1 '],
    ['a digit separator', '1_000'],
    ['a thousands comma', '1,000'],
    ['hex', '0x10'],
    ['a word', 'soon'],
    ['infinity', 'Infinity'],
    ['overflow', '1e400'],
  ])('rejects %s as null, never a number', (_name, text) => {
    expect(readSeconds(text)).toBeNull();
  });
});
