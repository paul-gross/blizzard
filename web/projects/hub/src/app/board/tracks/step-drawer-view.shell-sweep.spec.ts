import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import { settle, turnSegmentView } from 'fleet/testing';
import type { PlacedStep } from './step.model';
import type { EnvTimelineStepView } from './step.query';
import { StepDrawerView } from './step-drawer-view';

/** The design tokens are a global stylesheet, never loaded by a standalone component test —
 * inject the sheet's real text so the drawer lays out at its real sizes. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/**
 * The step drawer's Transcript section head with an executor a newer hub sends that this client
 * does not list — the tooled half of `blizzard-context:/verification/blizzard.md`'s
 * `web:shell-sweep` method: a real, headless-Chromium proof that the `executor <raw>` label
 * renders inside the section head with no horizontal overflow at 1280/1024px
 * (`bzh:visual-change-needs-a-render`). The drawer docks under the desktop `BoardPage` alone — the
 * mobile shell routes `/board` to the glance board — so no phone width reaches it.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const NOW = Date.parse('2026-07-13T12:00:00Z');

const STEP: PlacedStep = {
  environment_id: 'env_a',
  host_id: 'host_01',
  host_name: 'xps',
  workspace_id: 'ws_1',
  segment: {
    chunk_id: 'ch_01',
    cost_estimated: false,
    cost_usd: 0,
    ended_at: '2026-07-13T10:30:00Z',
    epoch: 2,
    escalation: null,
    escalation_open: false,
    executor: { kind: 'unknown', raw: 'a-newer-hub-executor' },
    exit_choice: 'pass',
    failed: false,
    graph_id: 'gr_1',
    graph_name: 'delivery',
    lease_id: 'lease_01',
    node_id: 'nd_build',
    node_name: 'build',
    project_id: null,
    runner_id: 'rn_01',
    runner_name: 'runner-one',
    started_at: '2026-07-13T10:00:00Z',
    title: null,
  },
};

const VIEW: EnvTimelineStepView = {
  artifact_keys: [],
  escalations: [],
  generated_at: '2026-07-13T12:00:00Z',
  invocations: [],
  spend: null,
  journey: [STEP],
  step: STEP,
};

describe('step drawer unlisted executor shell sweep (web:shell-sweep)', () => {
  it.each([1280, 1024])('labels the unlisted executor inside the Transcript head without overflow at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideRouter([])] });
    const fixture = TestBed.createComponent(StepDrawerView);
    fixture.componentRef.setInput('nowMs', NOW);
    fixture.componentRef.setInput('view', VIEW);
    fixture.componentRef.setInput('placed', STEP);
    fixture.componentRef.setInput('transcriptState', 'ready');
    fixture.componentRef.setInput('transcript', { turns: [turnSegmentView({ index: 0 })], truncated: false });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await settle(fixture);
      const head = root.querySelector<HTMLElement>('.sd-transcript fleet-kit-section-head')!;
      const label = head.querySelector<HTMLElement>('[data-testid="step-drawer-executor-unlisted"]');
      expect(label?.textContent?.trim()).toBe('executor a-newer-hub-executor');
      const labelBox = label!.getBoundingClientRect();
      const headBox = head.getBoundingClientRect();
      expect(labelBox.width).toBeGreaterThan(0);
      expect(labelBox.left).toBeGreaterThanOrEqual(headBox.left);
      expect(labelBox.right).toBeLessThanOrEqual(headBox.right + 0.5);
      expect(head.scrollWidth).toBeLessThanOrEqual(head.clientWidth);
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
      expect(root.querySelector('fleet-transcript-viewer')).toBeNull();
      expect(root.querySelector('[data-testid="step-drawer-transcript-none"]')).not.toBeNull();
    } finally {
      root.remove();
      fixture.destroy();
    }
  });
});

describe('step drawer joined lines shell sweep (web:shell-sweep)', () => {
  const MODEL = 'a-model-name-far-longer-than-any-drawer-has-the-room-to-show-beside-the-rest-of-the-identity-line'.repeat(2);
  const placed = (epoch: number, node_name: string, ended_at: string | null): PlacedStep => ({
    ...STEP,
    segment: { ...STEP.segment, epoch, node_name, ended_at, lease_id: `lease_0${epoch}`, started_at: `2026-07-13T1${epoch}:00:00Z` },
  });
  const HERE = placed(1, 'build', null);
  const JOINED: EnvTimelineStepView = {
    ...VIEW,
    step: HERE,
    journey: [placed(0, 'plan', '2026-07-13T11:00:00Z'), HERE, placed(2, 'verify', '2026-07-13T13:00:00Z')],
    invocations: [
      { kind: 'spawn', harness_id: 'claude-code', model: MODEL, input_tokens: 1, output_tokens: 1, cache_read_tokens: 0, cache_create_tokens: 0, cost_usd: 1, estimated_cost_usd: null, recorded_at: '2026-07-13T11:00:00Z' },
    ],
  };

  it.each([1280, 1024])('holds the identity line to one row, only the model clipping, and each neighbour link whole at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideRouter([])] });
    const fixture = TestBed.createComponent(StepDrawerView);
    fixture.componentRef.setInput('nowMs', NOW);
    fixture.componentRef.setInput('view', JOINED);
    fixture.componentRef.setInput('placed', HERE);
    fixture.componentRef.setInput('project', { name: 'Console', color: 'teal' });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await settle(fixture);
      const line = root.querySelector<HTMLElement>('.d-sub')!;
      const bounds = line.getBoundingClientRect();
      const items = ['.project', '.chunk', '.node', '.runner', '.model', 'fleet-kit-badge'].map((name) => line.querySelector<HTMLElement>(name)!);
      expect(line.querySelectorAll('.dot')).toHaveLength(items.length - 1);
      let right = bounds.left - 1;
      for (const item of items) {
        const box = item.getBoundingClientRect();
        expect(box.left, `${item.className} overlaps the item before it`).toBeGreaterThan(right);
        expect(Math.abs((box.top + box.bottom - bounds.top - bounds.bottom) / 2), `${item.className} left the row`).toBeLessThan(5);
        right = box.right;
      }
      expect(right).toBeLessThanOrEqual(bounds.right + 0.5);
      const model = items[4];
      expect(model.scrollWidth, 'the model does not clip').toBeGreaterThan(model.clientWidth);

      const around = root.querySelector<HTMLElement>('.sd-around')!.getBoundingClientRect();
      const [from, onTo] = [...root.querySelectorAll<HTMLElement>('.sd-nb')].map((link) => link.getBoundingClientRect());
      expect(from.left).toBeCloseTo(around.left, 0);
      expect(onTo.right).toBeCloseTo(around.right, 0);
      expect(root.querySelectorAll('.sd-nb .dot')).toHaveLength(2);
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
      fixture.destroy();
    }
  });
});
