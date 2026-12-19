import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page, userEvent } from 'vitest/browser';

import { KitLink } from './kit-link';
import { KitRef } from './kit-ref';

@Component({
  imports: [KitLink, KitRef],
  template: `
    <button type="button" data-testid="before">before</button>
    <span fleetKitRef data-testid="span-ref">C-3YJ9</span>
    <a fleetKitRef href="#ref" data-testid="anchor-ref">F-1RJ1</a>
    <a fleetKitLink href="#link" data-testid="anchor-link">Nightly sweep</a>
  `,
})
class Host {}

/** The design tokens are a global stylesheet the app build loads, never a standalone mount. */
async function loadDesignTokens(): Promise<void> {
  const style = document.createElement('style');
  style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  document.head.append(style);
}

/** A token's value as the browser computes a colour from it. */
function tokenColor(token: string): string {
  const probe = document.createElement('i');
  probe.style.color = `var(${token})`;
  document.body.append(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}

describe('KitRef and KitLink in a real browser', () => {
  const look = (testid: string) => getComputedStyle(page.getByTestId(testid).element());

  beforeEach(async () => {
    await loadDesignTokens();
    await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
    await TestBed.createComponent(Host).whenStable();
  });

  it('draws each in its role colour, undecorated at rest', () => {
    expect(tokenColor('--c-ref')).not.toBe(tokenColor('--c-link'));
    for (const [testid, token] of [['span-ref', '--c-ref'], ['anchor-ref', '--c-ref'], ['anchor-link', '--c-link']] as const) {
      expect(look(testid).color, testid).toBe(tokenColor(token));
      expect(look(testid).textDecorationLine, testid).toBe('none');
    }
  });

  it('underlines an anchor on hover, and never a span', async () => {
    for (const [testid, line] of [['anchor-ref', 'underline'], ['anchor-link', 'underline'], ['span-ref', 'none']] as const) {
      await userEvent.hover(page.getByTestId(testid));
      expect(look(testid).textDecorationLine, testid).toBe(line);
    }
  });

  it('skips the span on tab and rings each anchor in the focus colour', async () => {
    (page.getByTestId('before').element() as HTMLElement).focus();
    for (const testid of ['anchor-ref', 'anchor-link']) {
      await userEvent.tab();
      expect(document.activeElement, testid).toBe(page.getByTestId(testid).element());
      expect(look(testid).outlineStyle, testid).toBe('solid');
      expect(look(testid).outlineWidth, testid).toBe('1px');
      expect(look(testid).outlineColor, testid).toBe(tokenColor('--c-focus'));
    }
  });
});
