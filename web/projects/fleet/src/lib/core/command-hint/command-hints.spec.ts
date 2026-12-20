import { TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { CommandHint } from './command-hint.domain';
import { CommandHints } from './command-hints';

async function mount(hints: readonly CommandHint[]): Promise<HTMLElement> {
  const fixture = TestBed.createComponent(CommandHints);
  fixture.componentRef.setInput('hints', hints);
  fixture.componentRef.setInput('testid', 'h');
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('CommandHints', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('copies a runnable command as it is shown', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const el = await mount([{ label: 'Inspect', command: 'winter hub chunk get ch_1', runnable: true, needs: [] }]);
    const copy = el.querySelector<HTMLElement>('[data-testid="h-copy"]')!;
    expect(copy.getAttribute('aria-label')).toBe('Copy: winter hub chunk get ch_1');
    copy.click();
    expect(writeText).toHaveBeenCalledWith('winter hub chunk get ch_1');
  });

  it('offers no copy for a command missing a target, and names once what fills it', async () => {
    const needs = ['Set public_url.'];
    const el = await mount([
      { label: 'A', command: 'winter hub chunk get ch_1 --hub-url <hub>', runnable: false, needs },
      { label: 'B', command: 'winter hub chunk get ch_2 --hub-url <hub>', runnable: false, needs },
    ]);
    expect(el.textContent).toContain('--hub-url <hub>');
    expect(el.querySelector('[data-testid="h-copy"]')).toBeNull();
    expect([...el.querySelectorAll('[data-testid="h-need"]')].map((n) => n.textContent)).toEqual(needs);
  });
});
