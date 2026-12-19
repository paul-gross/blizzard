import { readTimeoutSeconds } from './work-source.domain';

describe('readTimeoutSeconds', () => {
  it.each([
    ['2.5', 2.5],
    [' 30 ', 30],
    ['.5', 0.5],
    ['1e1', 10],
  ])('reads %j', (text, seconds) => {
    expect(readTimeoutSeconds(text)).toBe(seconds);
  });

  it.each(['', ' ', '0', '-1', '1e400', 'soon'])('refuses %j', (text) => {
    expect(readTimeoutSeconds(text)).toBeNull();
  });
});
