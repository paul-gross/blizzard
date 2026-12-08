import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import { type KitFact, KitFactList } from 'fleet/kit';
import type { Session } from '../../core/auth/session.domain';
import { AccountView } from './account-view';

/**
 * The account page's profile values, painted as plain text through the kit fact list's value-colour hook, under a real
 * browser — see `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep.
 */
const ME: Session = {
  user_id: 'usr_01KXKVVF1J3D6H6VYZ3XYN3ADA',
  username: 'ada',
  display_name: 'Ada Lovelace',
  permissions: [],
  tenants: [],
  tenant_resolved: true,
};

/** A fact list whose host sets no hook, mounted beside the account page. */
@Component({
  selector: 'app-test-plain-facts',
  imports: [KitFactList],
  template: '<fleet-kit-fact-list [rows]="rows" />',
})
class TestPlainFacts {
  readonly rows: readonly KitFact[] = [{ label: 'Status', value: 'running' }];
}

describe('account view shell sweep (web:shell-sweep)', () => {
  for (const width of [1280, 390]) {
    it(`reads profile values in --text while an unhooked fact list stays --amber at width ${width}`, async () => {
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
      await TestBed.configureTestingModule({ imports: [AccountView, TestPlainFacts], providers: [provideZonelessChangeDetection()] }).compileComponents();
      const account = TestBed.createComponent(AccountView);
      account.componentRef.setInput('me', ME);
      const plain = TestBed.createComponent(TestPlainFacts);
      const roots = [account.nativeElement as HTMLElement, plain.nativeElement as HTMLElement];
      roots.forEach((root) => document.body.appendChild(root));
      try {
        await account.whenStable();
        await plain.whenStable();
        const values = [...roots[0].querySelectorAll('[data-testid="account-profile"] dd')];
        expect(values).toHaveLength(3);
        expect(colorOf('--text')).not.toBe(colorOf('--amber'));
        for (const value of values) expect(getComputedStyle(value).color).toBe(colorOf('--text'));
        expect(getComputedStyle(roots[1].querySelector('dd')!).color).toBe(colorOf('--amber'));
      } finally {
        roots.forEach((root) => root.remove());
        tokens.remove();
      }
    });
  }
});
