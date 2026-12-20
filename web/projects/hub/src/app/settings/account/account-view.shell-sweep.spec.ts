import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import type { Session } from '../../core/auth/session.domain';
import { AccountView } from './account-view';

/**
 * The account page's profile values, painted in the body role by the kit fact list, under a real browser — see `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep.
 */
const ME: Session = {
  user_id: 'usr_01KXKVVF1J3D6H6VYZ3XYN3ADA',
  username: 'ada',
  display_name: 'Ada Lovelace',
  permissions: [],
  tenants: [],
  tenant_resolved: true,
  public_url: 'https://hub.example.invalid',
};

describe('account view shell sweep (web:shell-sweep)', () => {
  for (const width of [1280, 390]) {
    it(`reads profile values in --c-body, never gold, at width ${width}`, async () => {
      await page.viewport(width, 800);
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      const colorOf = (token: string) => {
        const probe = document.createElement('span');
        probe.style.color = `var(${token})`;
        document.body.appendChild(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
      };
      TestBed.resetTestingModule();
      await TestBed.configureTestingModule({ imports: [AccountView], providers: [provideZonelessChangeDetection()] }).compileComponents();
      const account = TestBed.createComponent(AccountView);
      account.componentRef.setInput('me', ME);
      const root = account.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        await account.whenStable();
        const values = [...root.querySelectorAll('[data-testid="account-profile"] dd')];
        expect(values).toHaveLength(3);
        expect(colorOf('--c-body')).not.toBe(colorOf('--c-ref'));
        for (const value of values) expect(getComputedStyle(value).color).toBe(colorOf('--c-body'));
      } finally {
        root.remove();
        tokens.remove();
      }
    });
  }
});
