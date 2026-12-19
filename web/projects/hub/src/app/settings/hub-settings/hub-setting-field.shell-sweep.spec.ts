import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import type { HubSettingRow } from './hub-settings.domain';
import { groupsOf } from './hub-settings-draft.model';
import { HubSettingField } from './hub-setting-field';
import { HubSettingsView } from './hub-settings-view';

/**
 * The hub setting's controls, sized up to the prose around them, under a real browser — see
 * `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep.
 */
const row = (key: string, value: unknown): HubSettingRow => ({
  key, value, default: value, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null,
});

/** A text control, a number with a unit select, and a plain count with its unit text. */
const ROWS = [row('an_unlisted_setting', 'x'), row('action_pass_seconds', 300), row('egress.batch_limit', 500)];

describe('hub setting field shell sweep (web:shell-sweep)', () => {
  for (const width of [1680, 390]) {
    it(`binds field states and the settings TOC to their distinct roles at ${width}px`, async () => {
      await page.viewport(width, 800);
      const tokens = document.createElement('style');
      tokens.textContent = (await commands.readFile('projects/fleet/src/lib/core/design/tokens.css')) + `
        :root { --c-meta: rgb(11, 22, 33); --c-accent: rgb(44, 55, 66);
          --c-accent-wash: rgb(77, 88, 99); --c-selected: rgb(111, 122, 133); --c-bad: rgb(144, 155, 166); }
      `;
      document.head.appendChild(tokens);
      const rows = [
        row('default_setting', 'one'),
        { ...row('custom_setting', 'two'), source: 'entry' as const },
        row('dirty_setting', 'three'),
        row('action_pass_seconds', 300),
      ];
      const fields = groupsOf(rows, {
        dirty_setting: { text: 'changed', unit: 1, reset: false },
        action_pass_seconds: { text: 'invalid', unit: 1, reset: false },
      }).flatMap((group) => group.fields);
      const groups = [
        { id: 'first', title: 'First', intro: '', fields },
        { id: 'second', title: 'Second', intro: '', fields: [] },
      ];
      TestBed.resetTestingModule();
      await TestBed.configureTestingModule({ imports: [HubSettingsView], providers: [provideZonelessChangeDetection(), provideRouter([])] }).compileComponents();
      const fixture = TestBed.createComponent(HubSettingsView);
      const inputs: Record<string, unknown> = {
        allowed: true, identityPending: false, state: 'ready', groups, saving: false, fieldErrors: {}, formError: null,
        revisions: [], historyState: 'ready', hasNext: false, loadingNext: false,
      };
      for (const [key, value] of Object.entries(inputs)) fixture.componentRef.setInput(key, value);
      const root = fixture.nativeElement as HTMLElement;
      root.style.cssText = 'display:flex;width:100%;height:700px';
      document.body.appendChild(root);
      try {
        await fixture.whenStable();
        const chip = (key: string) => root.querySelector<HTMLElement>(`[data-testid="hub-setting-${key}-status"]`)!;
        expect(getComputedStyle(chip('default_setting')).color).toBe('rgb(11, 22, 33)');
        for (const key of ['custom_setting', 'dirty_setting']) {
          expect(getComputedStyle(chip(key)).color).toBe('rgb(44, 55, 66)');
          expect(getComputedStyle(chip(key)).borderColor).toBe('rgb(77, 88, 99)');
        }
        const edge = (key: string) => getComputedStyle(root.querySelector(`[data-testid="hub-setting-${key}"]`)!, '::before').backgroundColor;
        expect(edge('dirty_setting')).toBe('rgb(44, 55, 66)');
        expect(edge('action_pass_seconds')).toBe('rgb(144, 155, 166)');
        expect(getComputedStyle(root.querySelector('.savebar.active')!).borderColor).toBe('rgb(77, 88, 99)');
        const toc = root.querySelector<HTMLElement>('.toc')!;
        const current = root.querySelector<HTMLElement>('.toc-link.current[aria-current="true"]')!;
        expect(getComputedStyle(toc).display === 'none').toBe(width === 390);
        expect(getComputedStyle(current).color).toBe('rgb(111, 122, 133)');
        expect(getComputedStyle(current).borderLeftColor).toBe('rgb(111, 122, 133)');
        const scroller = root.querySelector<HTMLElement>('.scroller')!;
        scroller.scrollTop = scroller.scrollHeight;
        scroller.dispatchEvent(new Event('scroll'));
        await fixture.whenStable();
        const scrolled = root.querySelector<HTMLElement>('.toc-link.current[aria-current="true"]')!;
        expect(scrolled.textContent).toContain('Second');
        expect(getComputedStyle(scrolled).color).toBe('rgb(111, 122, 133)');
        expect(getComputedStyle(scrolled).borderLeftColor).toBe('rgb(111, 122, 133)');
      } finally {
        fixture.destroy();
        root.remove();
        tokens.remove();
      }
    });
  }

  for (const width of [1280, 390, 320]) {
    it(`draws every control 37px tall at --fs-md with no overflow at width ${width}`, async () => {
      await page.viewport(width, 800);
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      const probe = document.createElement('span');
      probe.style.fontSize = 'var(--fs-md)';
      document.body.appendChild(probe);
      const medium = getComputedStyle(probe).fontSize;
      probe.remove();

      const fields = groupsOf(ROWS, {}).flatMap((group) => group.fields);
      expect(fields).toHaveLength(ROWS.length);
      const mounted: HTMLElement[] = [];
      try {
        for (const field of fields) {
          TestBed.resetTestingModule();
          await TestBed.configureTestingModule({ imports: [HubSettingField], providers: [provideZonelessChangeDetection()] }).compileComponents();
          const fixture = TestBed.createComponent(HubSettingField);
          fixture.componentRef.setInput('field', field);
          const root = fixture.nativeElement as HTMLElement;
          document.body.appendChild(root);
          mounted.push(root);
          await fixture.whenStable();

          const key = field.spec.key;
          const controls = [...root.querySelectorAll<HTMLElement>('input.ctl, button.trigger')];
          expect(controls.length, `${key}: no control`).toBeGreaterThan(0);
          for (const control of controls) {
            expect(control.getBoundingClientRect().height, `${key}: ${control.className}`).toBe(37);
            expect(getComputedStyle(control).fontSize, `${key}: ${control.className}`).toBe(medium);
            expect(getComputedStyle(control).padding, `${key}: ${control.className}`).toBe('8px 12px');
          }
          const unit = root.querySelector<HTMLElement>('.unit');
          if (unit) expect(getComputedStyle(unit).fontSize, `${key}: unit text`).toBe(medium);
          const trigger = root.querySelector<HTMLElement>('button.trigger');
          if (trigger) {
            const rootFontSize = parseFloat(getComputedStyle(document.documentElement).fontSize);
            expect(trigger.getBoundingClientRect().width, `${key}: the unit trigger`).toBeGreaterThanOrEqual(7 * rootFontSize);
            expect(getComputedStyle(trigger).justifyContent).toBe('space-between');
            expect(trigger.getBoundingClientRect().width).toBe(trigger.closest('fleet-kit-select')!.getBoundingClientRect().width);
          }
          expect(root.scrollWidth, `${key}: overflows`).toBeLessThanOrEqual(root.clientWidth);
          expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
        }
        expect(mounted.some((root) => root.querySelector('button.trigger'))).toBe(true);
        expect(mounted.some((root) => root.querySelector('.unit'))).toBe(true);
      } finally {
        mounted.forEach((root) => root.remove());
        tokens.remove();
      }
    });
  }
});
