import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page, userEvent } from 'vitest/browser';

import { KitPanel } from './kit-panel';
import { KitSelectList } from './kit-select-list';
import { KitSelectRow } from './kit-select-row';
import { KitUrgencyPill } from './kit-urgency-pill';

/**
 * `KitSelectRow`'s default chrome and its `bare` opt-out, rendered — computed padding,
 * borders and backgrounds, and whether a flex rule on the host actually reaches the
 * projected children through the inner button, are layout and cascade claims jsdom
 * cannot make.
 *
 * Excluded from the default `ng test fleet` run (`angular.json`'s `test.exclude`) because
 * it needs `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */

@Component({
  imports: [KitSelectList, KitSelectRow],
  template: `
    <div fleetKitSelectList selectionMode="explicit" [softDisabled]="false" [wrap]="false" focusMode="activedescendant" value="plain">
      <fleet-kit-select-row value="plain" label="Plain" testid="plain-btn"><span>Plain</span></fleet-kit-select-row>
      <fleet-kit-select-row class="flex-host" value="bare" label="Bare" bare testid="bare-btn">
        <span class="a">A</span><span class="b">B</span>
      </fleet-kit-select-row>
      <fleet-kit-select-row value="tinted" label="Tinted" projectColor="#336699" testid="tinted-btn"><span>Tinted</span></fleet-kit-select-row>
      <fleet-kit-select-row value="tinted-bare" label="Tinted bare" projectColor="#336699" bare testid="tinted-bare-btn"><span>Tinted bare</span></fleet-kit-select-row>
    </div>
    <div fleetKitSelectList selectionMode="explicit" [softDisabled]="false" [wrap]="false" focusMode="activedescendant" value="tinted-sel">
      <fleet-kit-select-row value="tinted-sel" label="Tinted selected" projectColor="#336699" testid="tinted-sel-btn"><span>Tinted selected</span></fleet-kit-select-row>
    </div>
    <div fleetKitSelectList selectionMode="explicit" [softDisabled]="false" [wrap]="false" focusMode="activedescendant" value="tinted-bare-sel">
      <fleet-kit-select-row value="tinted-bare-sel" label="Tinted bare selected" projectColor="#336699" bare testid="tinted-bare-sel-btn"><span>Tinted bare selected</span></fleet-kit-select-row>
    </div>
  `,
  styles: `
    .flex-host {
      display: flex;
      flex-direction: row;
      align-items: center;
      gap: 12px;
    }
  `,
})
class Host {}

@Component({
  imports: [KitPanel, KitSelectList, KitSelectRow],
  template: `
    <fleet-kit-panel label="Records" [inset]="false">
      <div fleetKitSelectList selectionMode="explicit" [softDisabled]="false" [wrap]="false" focusMode="activedescendant" value="one">
        <fleet-kit-select-row value="one" label="One"><span class="text">One</span></fleet-kit-select-row>
      </div>
    </fleet-kit-panel>
  `,
})
class PanelHost {}

const longName = 'UnbrokenUrgencyName'.repeat(8);

@Component({
  imports: [KitUrgencyPill],
  template: `<fleet-kit-urgency-pill [name]="name" color="cyan" description="Details" />`,
  styles: `:host { display: block; width: 100%; }`,
})
class UrgencyHost {
  readonly name = longName;
}

describe('KitUrgencyPill narrow layout', () => {
  it('clamps an unbroken name while retaining its accessible name and tooltip', async () => {
    await page.viewport(320, 800);
    await TestBed.configureTestingModule({
      imports: [UrgencyHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(UrgencyHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const pill = root.querySelector<HTMLElement>('.pill')!;
      const name = root.querySelector<HTMLElement>('.name')!;
      expect(pill.getBoundingClientRect().right).toBeLessThanOrEqual(document.documentElement.clientWidth);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
      expect(name.scrollWidth).toBeGreaterThan(name.clientWidth);
      expect(getComputedStyle(name).textOverflow).toBe('ellipsis');
      expect(pill.getAttribute('aria-label')).toBe(longName);
      await userEvent.hover(pill);
      await expect.poll(() => document.body.textContent).toContain(`${longName} — Details`);
    } finally {
      root.remove();
    }
  });
});

/** The design tokens are a global stylesheet the app build loads, never a standalone mount. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

function tokenBackground(token: string): string {
  const probe = document.createElement('span');
  probe.style.backgroundColor = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).backgroundColor;
  probe.remove();
  return color;
}

describe('KitSelectRow shell sweep', () => {
  for (const width of [800, 390, 320]) {
    it(`keeps the default chrome and strips it under bare at ${width}px`, async () => {
      await page.viewport(width, 800);
      await loadDesignTokens();
      await TestBed.configureTestingModule({
        imports: [Host],
        providers: [provideZonelessChangeDetection()],
      }).compileComponents();
      const fixture = TestBed.createComponent(Host);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        const plainRow = root.querySelector<HTMLElement>('[data-testid="plain-btn"]')!;
        expect(plainRow.getAttribute('role')).toBe('option');
        expect(plainRow.getAttribute('aria-selected')).toBe('true');
        const plain = plainRow.querySelector<HTMLElement>('.row')!;
        const plainStyle = getComputedStyle(plain);
        expect(plainStyle.paddingTop).toBe('6px');
        expect(plainStyle.paddingLeft).toBe('10px');
        expect(plainStyle.paddingRight).toBe('12px');
        expect(plainStyle.borderBottomWidth).toBe('1px');
        expect(plainStyle.borderLeftWidth).toBe('2px');
        expect(plainStyle.backgroundColor).toBe(tokenBackground('--surface-selected'));

        const bare = root.querySelector<HTMLElement>('[data-testid="bare-btn"] .row')!;
        for (const hovered of [false, true]) {
          if (hovered) await userEvent.hover(bare);
          const style = getComputedStyle(bare);
          expect(style.paddingTop).toBe('0px');
          expect(style.paddingLeft).toBe('0px');
          expect(style.borderBottomWidth).toBe('0px');
          expect(style.borderLeftWidth).toBe('0px');
          expect(style.backgroundColor).toBe('rgba(0, 0, 0, 0)');
        }

        const a = root.querySelector<HTMLElement>('.a')!.getBoundingClientRect();
        const b = root.querySelector<HTMLElement>('.b')!.getBoundingClientRect();
        expect(Math.abs(a.top + a.height / 2 - (b.top + b.height / 2))).toBeLessThanOrEqual(1);
        expect(b.left - a.right).toBeCloseTo(12, 0);
      } finally {
        root.remove();
      }
    });
  }

  it.each([800, 390])("starts its content on an edge-to-edge panel's label line at %ipx", async (width) => {
    await page.viewport(width, 800);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [PanelHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(PanelHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      const label = root.querySelector<HTMLElement>('.lbl')!.getBoundingClientRect();
      const text = root.querySelector<HTMLElement>('.text')!.getBoundingClientRect();
      expect(text.left).toBeCloseTo(label.left, 0);
    } finally {
      root.remove();
    }
  });

  it('shows a project tint resting, hovered and selected, bare rows included', async () => {
    await page.viewport(390, 800);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [Host],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(Host);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      const mixed = (share: number): string => {
        const probe = document.createElement('span');
        probe.style.backgroundColor = `color-mix(in srgb-linear, #336699 ${share}%, black)`;
        document.body.appendChild(probe);
        const color = getComputedStyle(probe).backgroundColor;
        probe.remove();
        return color;
      };
      const plain = root.querySelector<HTMLElement>('[data-testid="plain-btn"] .row')!;
      for (const testid of ['tinted-btn', 'tinted-bare-btn']) {
        const row = root.querySelector<HTMLElement>(`[data-testid="${testid}"] .row`)!;
        expect(getComputedStyle(row).backgroundColor).toBe(mixed(2));
        await userEvent.hover(row);
        expect(getComputedStyle(row).backgroundColor).toBe(mixed(3.5));
      }
      for (const testid of ['tinted-sel-btn', 'tinted-bare-sel-btn']) {
        const row = root.querySelector<HTMLElement>(`[data-testid="${testid}"] .row`)!;
        expect(getComputedStyle(row).backgroundColor).toBe(mixed(5));
        await userEvent.hover(row);
        expect(getComputedStyle(row).backgroundColor).toBe(mixed(5));
      }
      // An untinted row keeps the kit's own surface.
      expect(getComputedStyle(plain).backgroundColor).not.toBe(mixed(2));
    } finally {
      root.remove();
    }
  });

  it('outlines the active row only while the list has keyboard focus', async () => {
    await page.viewport(800, 800);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [Host],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(Host);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      const plain = root.querySelector<HTMLElement>('[data-testid="plain-btn"] .row')!;
      const bare = root.querySelector<HTMLElement>('[data-testid="bare-btn"] .row')!;
      const outline = (el: HTMLElement) => `${getComputedStyle(el).outlineStyle} ${getComputedStyle(el).outlineWidth}`;
      expect(getComputedStyle(plain).outlineStyle).toBe('none');
      await userEvent.keyboard('{Tab}');
      expect(outline(plain)).toBe('solid 1px');
      // A bare row draws no outline of its own; its consumer does.
      await userEvent.keyboard('{ArrowDown}');
      expect(getComputedStyle(plain).outlineStyle).toBe('none');
      expect(getComputedStyle(bare).outlineStyle).toBe('none');
      await userEvent.keyboard('{ArrowUp}');
      expect(outline(plain)).toBe('solid 1px');
      (document.activeElement as HTMLElement).blur();
      expect(getComputedStyle(plain).outlineStyle).toBe('none');
    } finally {
      root.remove();
    }
  });
});
