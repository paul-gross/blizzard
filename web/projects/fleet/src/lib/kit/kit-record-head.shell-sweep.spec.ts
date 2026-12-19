import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import { KitButton } from './kit-button';
import { KitJoinPart } from './kit-dot-join';
import { KitRecordHead } from './kit-record-head';
import { KitSwatch } from './kit-swatch';

/**
 * `KitRecordHead`'s layout, rendered — jsdom evaluates no `@container` rule and lays nothing out. At 560px of its own
 * inline size the actions sit beside the name and at 559px on a row below it, trailing-aligned either way; the
 * hairline spans the head; the lead stays level with the name's first line; and long content wraps inside the head.
 *
 * Excluded from the default `ng test fleet` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */

@Component({
  imports: [KitButton, KitJoinPart, KitRecordHead, KitSwatch],
  template: `
    <fleet-kit-record-head [style.width.px]="width()" [name]="name()">
      <fleet-kit-swatch fleetKitRecordLead color="#336699" label="Platform" />
      <ng-template fleetKitJoinPart>{{ part() }}</ng-template>
      <ng-container fleetKitRecordActions>
        @for (action of actions(); track action) {
          <fleet-kit-button>{{ action }}</fleet-kit-button>
        }
      </ng-container>
    </fleet-kit-record-head>
  `,
})
class Host {
  readonly width = signal(560);
  readonly name = signal('Nightly sweep');
  readonly part = signal('enabled');
  readonly actions = signal(['Run…', 'Edit', 'Retire']);
}

async function withHead(body: (at: (width: number) => Promise<void>, root: HTMLElement, host: Host) => Promise<void>) {
  await page.viewport(1280, 800);
  const styleEl = document.createElement('style');
  styleEl.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  document.head.appendChild(styleEl);
  await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
  const fixture = TestBed.createComponent(Host);
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  const at = async (width: number) => {
    fixture.componentInstance.width.set(width);
    await fixture.whenStable();
    await new Promise((resolve) => requestAnimationFrame(resolve));
  };
  try {
    await body(at, root, fixture.componentInstance);
  } finally {
    root.remove();
    styleEl.remove();
  }
}

const box = (root: HTMLElement, selector: string) => root.querySelector<HTMLElement>(selector)!.getBoundingClientRect();

describe('KitRecordHead shell sweep', () => {
  it('keeps the actions beside the name at 560px and moves them below it at 559px, trailing-aligned', async () => {
    await withHead(async (at, root) => {
      await at(560);
      expect(box(root, '.actions').top).toBeLessThan(box(root, '.name').bottom);
      expect(box(root, '.actions').left).toBeGreaterThanOrEqual(box(root, '.ident').right);
      expect(box(root, '.actions').right).toBeCloseTo(box(root, '.head').right, 0);

      await at(559);
      expect(box(root, '.actions').top).toBeGreaterThanOrEqual(box(root, '.ident').bottom);
      expect(box(root, '.actions').right).toBeCloseTo(box(root, '.head').right, 0);
    });
  });

  it('draws one hairline the width of the head', async () => {
    await withHead(async (at, root) => {
      await at(700);
      const head = root.querySelector<HTMLElement>('.head')!;
      expect(getComputedStyle(head).borderBottomWidth).toBe('1px');
      expect(head.getBoundingClientRect().width).toBe(700);
    });
  });

  it.each([1200, 560, 366, 296])('wraps a long name, part and action set inside the head at %ipx', async (width) => {
    await withHead(async (at, root, host) => {
      host.name.set('Docstrings that narrate a parameter the function they document no longer takes');
      host.part.set('web/projects/hub/src/app/garden/routines/routine-panel/routine-panel-recent-runs.css:42');
      host.actions.set(['Resolve', 'Confirm gone', "Won't fix", 'Not a finding']);
      await at(width);
      const head = root.querySelector<HTMLElement>('.head')!;
      expect(head.scrollWidth).toBeLessThanOrEqual(head.clientWidth);
      expect(box(root, '.ident').width).toBeGreaterThanOrEqual(box(root, '.head').width * 0.4 - 1);
      for (const button of Array.from(root.querySelectorAll('button'))) {
        expect(button.getBoundingClientRect().right).toBeLessThanOrEqual(box(root, '.head').right + 1);
      }

      // The swatch is level with the name's first line, not centred on the wrapped block.
      const firstLine = root.querySelector('.name')!.getClientRects()[0];
      const swatch = box(root, '.swatch');
      expect(Math.abs((swatch.top + swatch.bottom) / 2 - (firstLine.top + firstLine.bottom) / 2)).toBeLessThan(4);
      expect(swatch.right).toBeLessThan(firstLine.left);
    });
  });
});
