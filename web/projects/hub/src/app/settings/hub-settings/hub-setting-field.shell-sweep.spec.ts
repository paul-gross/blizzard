import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import type { HubSettingRow } from './hub-settings.domain';
import { groupsOf } from './hub-settings-draft.model';
import { HubSettingField } from './hub-setting-field';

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
