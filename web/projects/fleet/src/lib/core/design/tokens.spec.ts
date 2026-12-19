import { readFileSync } from 'node:fs';

// The design-token stylesheet is the single owner of the mission-control color
// layer. This test asserts the stylesheet is present and carries the load-bearing
// tokens with their exact values, so an accidental edit or drop is caught. Read from disk
// (relative to the workspace root the runner runs from) rather than imported —
// the build pipeline turns a `.css` import into a lazy chunk, not a string.
const TOKENS_PATH = 'projects/fleet/src/lib/core/design/tokens.css';
const tokensCss = readFileSync(TOKENS_PATH, 'utf8');

describe('design tokens', () => {
  it('defines a :root custom-property block', () => {
    expect(tokensCss).toContain(':root');
    expect(tokensCss).toContain('--mono:');
  });

  it('carries the mission-control palette verbatim', () => {
    const expected: Record<string, string> = {
      '--bg': '#020407',
      '--panel': '#050911',
      '--bezel': '#1d2b44',
      '--amber': '#f2b25c',
      '--amber-hi': '#ffcf8a',
      '--amber-dim': '#8f7548',
      '--amber-faint': '#4d4130',
      '--orange': '#ff8c42',
      '--orange-dim': '#6e3a1c',
      '--orange-faint': '#3d2618',
      '--snow': '#eef4fb',
      '--cyan': '#5cd1e5',
      '--cyan-dim': '#2b6675',
      '--red': '#f05c6c',
      '--red-dim': '#7a3540',
      '--red-wash-text': '#ffd9dd',
      '--green': '#4fc57e',
      '--green-dim': '#2b5c40',
      '--grey': '#5c5c5c',
      '--grey-dim': '#3d3d3d',
      '--label': '#98a8bd',
      '--label-dim': '#7f91a9',
      '--text': '#b8c6d8',
      '--black': '#000',
    };
    for (const [name, value] of Object.entries(expected)) {
      expect(tokensCss).toContain(`${name}: ${value};`);
    }
  });

  it('maps roles and visualization categories directly to the palette', () => {
    const aliases = {
      '--c-name': '--snow',
      '--c-body': '--text',
      '--c-ref': '--amber-hi',
      '--c-emphasis': '--amber-hi',
      '--c-link': '--cyan',
      '--c-selected': '--cyan',
      '--c-meta': '--label',
      '--c-meta-dim': '--label-dim',
      '--c-focus': '--cyan',
      '--c-accent': '--cyan',
      '--c-neutral': '--grey',
      '--c-neutral-dim': '--grey-dim',
      '--c-bad': '--red',
      '--c-good': '--green',
      '--c-warn': '--orange',
      '--c-bad-wash': '--red-dim',
      '--c-bad-wash-text': '--red-wash-text',
      '--c-good-wash': '--green-dim',
      '--c-warn-wash': '--orange-dim',
      '--c-warn-faint': '--orange-faint',
      '--c-emphasis-wash': '--amber-dim',
      '--c-emphasis-faint': '--amber-faint',
      '--c-selected-wash': '--cyan-dim',
      '--c-accent-wash': '--cyan-dim',
      '--viz-graph-exec-hub': '--amber',
      '--viz-graph-exec-runner': '--violet',
      '--viz-graph-exec-shell': '--magenta',
      '--viz-graph-incident': '--cyan-dim',
      '--viz-graph-retry': '--amber',
      '--viz-transcript-env': '--cyan',
      '--viz-transcript-env-wash': '--cyan-dim',
      '--viz-transcript-tool': '--green',
      '--viz-transcript-tool-wash': '--green-dim',
      '--viz-transcript-thinking': '--amber',
      '--viz-transcript-thinking-wash': '--amber-dim',
      '--viz-transcript-sidechain': '--amber',
      '--viz-transcript-sidechain-wash': '--amber-dim',
      '--viz-lane-ready': '--cyan',
      '--viz-graph-migration': '--cyan',
      '--viz-graph-migration-wash': '--cyan-dim',
    };
    for (const [name, target] of Object.entries(aliases)) {
      expect(tokensCss).toContain(`${name}: var(${target});`);
    }
  });

  it('preserves the track step shades and run hues in order', () => {
    const shades = [
      '#2a3140', '#353d4d', '#444c5b', '#555d6a', '#6b727c', '#858b92', '#a6aaae', '#cfd0cc',
    ];
    const hues = ['#3f8fd8', '#e3913a', '#4fb59a', '#a879d8'];
    shades.forEach((shade, i) => expect(tokensCss).toContain(`--viz-track-shade-${i + 1}: ${shade};`));
    hues.forEach((hue, i) => expect(tokensCss).toContain(`--viz-track-hue-${i}: ${hue};`));
  });

  it('keeps the muted text tokens legible and ordered', () => {
    const token = (name: string): string =>
      new RegExp(`${name}: (#[0-9a-f]{6})`).exec(tokensCss)![1];
    const luminance = (hex: string): number => {
      const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(hex.slice(i, i + 2), 16) / 255;
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const contrast = (a: string, b: string): number => {
      const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };
    for (const name of ['--label', '--label-dim']) {
      for (const bg of ['--bg', '--panel', '--panel-deep']) {
        expect(contrast(token(name), token(bg))).toBeGreaterThanOrEqual(4.5);
      }
      expect(contrast(token(name), token('--panel-hi'))).toBeGreaterThanOrEqual(3);
    }
    const order = ['--label-dim', '--label', '--text', '--snow'].map((n) => luminance(token(n)));
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(new Set(order).size).toBe(order.length);
  });

  it('carries the overlay opacity scale (issue #78) verbatim', () => {
    const expected: Record<string, string> = {
      '--overlay-20': 'rgba(0, 0, 0, 0.2)',
      '--overlay-25': 'rgba(0, 0, 0, 0.25)',
      '--overlay-30': 'rgba(0, 0, 0, 0.3)',
      '--overlay-35': 'rgba(0, 0, 0, 0.35)',
      '--overlay-40': 'rgba(0, 0, 0, 0.4)',
      '--overlay-45': 'rgba(0, 0, 0, 0.45)',
      '--overlay-90': 'rgba(0, 0, 0, 0.9)',
    };
    for (const [name, value] of Object.entries(expected)) {
      expect(tokensCss).toContain(`${name}: ${value};`);
    }
  });
});
