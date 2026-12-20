import { provideZonelessChangeDetection, type Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import { HostRecordsView } from './host-records-view';
import { SettingsHistoryView } from './settings-history-view';
import { SettingsRecordView } from './settings-record-view';

const badge = { label: 'active', tone: 'running' };
const row = (key: string) => ({
  key, name: key, value: 'a long setting value that wraps inside the panel', source: 'default',
  lifetime: badge, writtenAt: null, writtenBy: null, editable: true,
});
const cases: { component: Type<unknown>; inputs: Record<string, unknown>; selector: string; row: string }[] = [
  {
    component: HostRecordsView,
    inputs: {
      kind: 'workspace', title: 'Workspaces', state: 'ready',
      records: ['workspace-one', 'workspace-two'].map((key) => ({
        key, state: badge, retired: false, settings: [], verbs: { edit: true, retire: true, enable: false },
      })),
    },
    selector: '.rows', row: '.row',
  },
  {
    component: SettingsRecordView,
    inputs: {
      title: 'Host', recordId: 'host', state: 'ready', line: null,
      groups: [{ table: '', rows: [row('agents'), row('runner_prompt_file')] }],
    },
    selector: '.keys', row: '.key',
  },
  {
    component: SettingsHistoryView,
    inputs: {
      title: 'Host', recordId: 'host', state: 'ready',
      changes: [1, 2].map((id) => ({
        id, revision: id, op: 'edit', actor: 'operator', door: 'page', at: '2026-11-20T22:13:00Z',
        diff: [{ key: 'agents', old: '1', new: '2' }],
      })),
    },
    selector: '.changes', row: '.change',
  },
];

describe('runner settings lists shell sweep', () => {
  for (const { component, inputs, selector, row: rowSelector } of cases) {
    it(`keeps ${selector} divided and bounded at desktop and phone widths`, async () => {
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      await TestBed.configureTestingModule({ imports: [component], providers: [provideZonelessChangeDetection()] }).compileComponents();
      const fixture = TestBed.createComponent(component);
      for (const [key, value] of Object.entries(inputs)) fixture.componentRef.setInput(key, value);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        await fixture.whenStable();
        for (const width of [1280, 390, 320]) {
          await page.viewport(width, 800);
          await new Promise((resolve) => requestAnimationFrame(resolve));
          const list = root.querySelector<HTMLElement>(`fleet-kit-divided-list${selector}`)!;
          const items = [...list.querySelectorAll<HTMLElement>(':scope > ul > li, :scope > ol > li')];
          expect(items, `${selector} at ${width}`).toHaveLength(2);
          expect(root.scrollWidth, `${selector} at ${width}`).toBeLessThanOrEqual(root.clientWidth);
          expect(list.scrollWidth, `${selector} at ${width}`).toBeLessThanOrEqual(list.clientWidth);
          items.forEach((item, i) => {
            expect(getComputedStyle(item).borderTopWidth).toBe(i ? '1px' : '0px');
            expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
            const content = item.querySelector<HTMLElement>(rowSelector)!;
            expect(getComputedStyle(content).borderTopWidth).toBe('0px');
            expect(getComputedStyle(content).borderBottomWidth).toBe('0px');
            expect(content.scrollWidth).toBeLessThanOrEqual(content.clientWidth);
          });
        }
      } finally {
        root.remove();
        tokens.remove();
        fixture.destroy();
      }
    });
  }
});
