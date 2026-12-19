import { provideZonelessChangeDetection, type Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { hostRunnerView, runnerDashboardView, settle, stubError, stubRunnerClient } from 'fleet/testing';
import { commands, page } from 'vitest/browser';

import { BoardRail } from '../board/rail/board-rail';
import { FactLog } from '../events/fact-log';

/** Each view by the component that mounts it and its own root — the open asks through the rail that hosts them. */
const VIEWS: readonly { name: string; component: Type<unknown>; inputs?: Record<string, unknown>; view: string; notice: string }[] = [
  { name: 'fact log', component: FactLog, view: 'fact-log', notice: 'facts-unreachable' },
  { name: 'open asks', component: BoardRail, inputs: { openAskCount: 0 }, view: 'local-asks', notice: 'asks-unreachable' },
];

/** The box `el`'s text is drawn in, whatever box the element itself takes. */
function textBox(el: Element): DOMRect {
  const range = document.createRange();
  range.selectNodeContents(el);
  return range.getBoundingClientRect();
}

async function loadDesignTokens(): Promise<HTMLStyleElement> {
  const style = document.createElement('style');
  style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  document.head.appendChild(style);
  return style;
}

describe('unread runner notices beside the status line (web:shell-sweep)', () => {
  for (const { name, component, inputs, view, notice } of VIEWS) {
    for (const { down, state } of [
      { down: ['rn_2'], state: 'empty' },
      { down: ['rn_1', 'rn_2'], state: 'error' },
    ]) {
      it(`keeps the ${state} text of the ${name} clear below every notice at phone and desktop widths`, async () => {
        const tokens = await loadDesignTokens();
        const stub = stubRunnerClient({
          'GET /api/host/runners': () => ({
            items: [
              hostRunnerView({ runner_id: 'rn_1', name: 'r1' }),
              hostRunnerView({ runner_id: 'rn_2', name: 'r-claude-with-a-long-host-name-two' }),
            ],
          }),
          'GET /api/host/environments': () => ({ workspaces: [] }),
          'GET /api/host/workspaces': () => ({ items: [] }),
          'GET /api/host/subscriptions': () => ({ items: [] }),
          'GET /runners/{runner_id}/api/leases': () => ({ items: [] }),
          'GET /runners/{runner_id}/api/dashboard': (_request, { runner_id }) =>
            down.includes(runner_id) ? stubError(503, { detail: 'down' }) : runnerDashboardView({}),
        });
        await TestBed.configureTestingModule({
          imports: [component],
          providers: [
            provideZonelessChangeDetection(),
            provideRouter([]),
            provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
          ],
        }).compileComponents();
        const fixture = TestBed.createComponent(component);
        for (const [key, value] of Object.entries(inputs ?? {})) fixture.componentRef.setInput(key, value);
        const root = fixture.nativeElement as HTMLElement;
        document.body.appendChild(root);
        try {
          await vi.waitFor(async () => {
            await settle(fixture);
            expect(root.querySelectorAll(`[data-testid="${notice}"]`)).toHaveLength(down.length);
            expect(root.querySelector(`[data-testid="${view}"] .status`)?.classList.contains('error')).toBe(state === 'error');
          });
          for (const width of [320, 390, 1280]) {
            await page.viewport(width, 800);
            const notices = [...root.querySelectorAll(`[data-testid="${notice}"]`)].map(textBox);
            const status = textBox(root.querySelector(`[data-testid="${view}"] .status`)!);
            expect(status.height).toBeGreaterThan(0);
            expect(status.top, `width ${width}`).toBeGreaterThanOrEqual(Math.max(...notices.map((box) => box.bottom)));
          }
        } finally {
          root.remove();
          tokens.remove();
          fixture.destroy();
          stub.restore();
        }
      });
    }
  }
});
