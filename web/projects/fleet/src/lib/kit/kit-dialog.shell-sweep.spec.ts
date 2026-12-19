import { Component, provideZonelessChangeDetection, signal, type Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form, FormField, submit } from '@angular/forms/signals';
import { commands, page, userEvent } from 'vitest/browser';

import { KitButton } from './kit-button';
import { KitDialog } from './kit-dialog';
import { KitField } from './kit-field';
import { KitForm } from './kit-form';
import { KitMarkdown } from './kit-markdown';
import { KitProseBlock } from './kit-prose-block';
import { KitTextInput } from './kit-text-input';

/**
 * `KitDialog`'s own half of `web:shell-sweep`
 * (`blizzard-context:/verification/blizzard.md` bzh:web-shell-sweep)
 * — the modal shell's three claims jsdom cannot evaluate: the scrim genuinely covers
 * the full viewport (a real `getBoundingClientRect` against `window.inner*`), the
 * panel centres itself and its own `.body` scrolls a tall projection while the page
 * behind it does not, and `CdkTrapFocus` — a real focus-management directive, not a
 * plain DOM assertion — keeps repeated real `Tab` presses cycling inside the panel
 * rather than escaping to the page. A second claim is real-browser only too: a control disabled while it holds focus
 * drops focus to `<body>`, so after a refused save a real Escape still closes only because the dialog takes focus back.
 *
 * Excluded from the default `ng test fleet` run (`angular.json`'s `test.exclude`)
 * because it needs `--browsers=ChromiumHeadless`, not jsdom — run it via
 * `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
@Component({
  imports: [KitDialog],
  template: `
    <div style="height: 3000px;">tall page content, above the dialog</div>
    <fleet-kit-dialog [open]="true" ariaLabel="Sweep dialog" testid="sweep-dialog" (closed)="closes += 1">
      <a fleetKitDialogHeader href="javascript:void(0)" data-testid="sweep-header-link">Header link</a>
      <div style="height: 2000px;" data-testid="sweep-tall-body">
        <input data-testid="sweep-body-input" placeholder="body field" />
      </div>
      <button fleetKitDialogFooter type="button" data-testid="sweep-footer-button">Footer button</button>
    </fleet-kit-dialog>
  `,
})
class SweepHost {
  closes = 0;
}

@Component({
  imports: [KitDialog],
  template: `
    <fleet-kit-dialog [open]="true" ariaLabel="Default" testid="default-width">Default</fleet-kit-dialog>
    <fleet-kit-dialog [open]="true" width="form" ariaLabel="Form" testid="form-width">Form</fleet-kit-dialog>
    <fleet-kit-dialog [open]="true" width="wide" ariaLabel="Wide" testid="wide-width">Wide</fleet-kit-dialog>
  `,
})
class WidthHost {}

@Component({
  imports: [KitMarkdown, KitProseBlock],
  template: `
    <fleet-kit-markdown [text]="text" />
    <fleet-kit-prose-block [text]="text" />
  `,
})
class ProseHost {
  readonly text = 'A representative passage of prose that wraps naturally. '.repeat(100);
}

describe('Kit reading measures (web:shell-sweep)', () => {
  it('renders each named width and clamps on a phone, ignoring the retired override', async () => {
    await page.viewport(1600, 900);
    await TestBed.configureTestingModule({ imports: [WidthHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(WidthHost);
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--kit-dialog-width', '200px');
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      for (const [id, width] of [['default-width', 560], ['form-width', 640], ['wide-width', 1120]] as const) {
        expect(root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!.getBoundingClientRect().width).toBeCloseTo(width, 0);
      }
      await page.viewport(375, 800);
      for (const id of ['default-width', 'form-width', 'wide-width']) {
        expect(root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!.getBoundingClientRect().width).toBeCloseTo(327, 0);
      }
    } finally {
      fixture.destroy();
      root.remove();
    }
  });

  it('caps each standalone prose part but fills a narrower container', async () => {
    await page.viewport(1600, 900);
    const style = document.createElement('style');
    style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
    document.head.appendChild(style);
    await TestBed.configureTestingModule({ imports: [ProseHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(ProseHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      for (const [container, expected] of [[1500, 1200], [600, 600]] as const) {
        root.style.width = `${container}px`;
        for (const selector of ['fleet-kit-markdown', 'fleet-kit-prose-block']) {
          expect(root.querySelector<HTMLElement>(selector)!.getBoundingClientRect().width, `${selector} at ${container}`).toBeCloseTo(expected, 0);
        }
      }
    } finally {
      fixture.destroy();
      root.remove();
      style.remove();
    }
  });
});

describe('KitDialog shell sweep (web:shell-sweep, blizzard#399 D6)', () => {
  it('covers the viewport, centres and self-scrolls the panel, and keeps focus inside', async () => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);

    await page.viewport(1024, 768);
    await TestBed.configureTestingModule({
      imports: [SweepHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(SweepHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    await new Promise((resolve) => requestAnimationFrame(resolve));

    try {
      // The scrim covers the full viewport — not merely the dialog's own content box.
      const scrim = root.querySelector<HTMLElement>('.scrim')!;
      const scrimRect = scrim.getBoundingClientRect();
      expect(scrimRect.left, 'scrim left edge').toBeLessThanOrEqual(0);
      expect(scrimRect.top, 'scrim top edge').toBeLessThanOrEqual(0);
      expect(scrimRect.right, 'scrim right edge').toBeGreaterThanOrEqual(window.innerWidth);
      expect(scrimRect.bottom, 'scrim bottom edge').toBeGreaterThanOrEqual(window.innerHeight);

      // The panel is centred: near-equal gaps on either side of the viewport.
      const panel = root.querySelector<HTMLElement>('[data-testid="sweep-dialog"]')!;
      const panelRect = panel.getBoundingClientRect();
      const leftGap = panelRect.left;
      const rightGap = window.innerWidth - panelRect.right;
      expect(Math.abs(leftGap - rightGap), `left gap ${leftGap} vs right gap ${rightGap}`).toBeLessThan(2);

      // The panel's own body scrolls a tall projection; the page behind it does not.
      const body = root.querySelector<HTMLElement>('.p-body')!;
      expect(body.scrollHeight, 'body content must actually overflow to prove the scroll claim').toBeGreaterThan(
        body.clientHeight,
      );
      body.scrollTop = 500;
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(body.scrollTop, "the panel's own body must genuinely scroll").toBeGreaterThan(0);
      expect(document.scrollingElement?.scrollTop ?? 0, 'the page behind the dialog must not scroll').toBe(0);

      // Focus containment: CdkTrapFocusAutoCapture moves focus into the panel on open,
      // and repeated real Tab presses never let it escape to the page's own content.
      expect(panel.contains(document.activeElement), 'focus must land inside the panel on open').toBe(true);
      for (let i = 0; i < 8; i += 1) {
        await userEvent.tab();
        expect(panel.contains(document.activeElement), `tab ${i}: focus escaped the panel to ${document.activeElement?.outerHTML}`).toBe(
          true,
        );
      }
    } finally {
      root.remove();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

/** A dialog saving through `KitForm`: `refuse` settles the save its Save started with a refusal on the field or on
 * the form line, focusing a field it names as `submitForm` does. */
@Component({
  imports: [KitDialog, KitForm, KitField, KitTextInput, FormField],
  template: `
    <fleet-kit-dialog [open]="true" ariaLabel="Form dialog" testid="form-dialog" (closed)="closes += 1">
      <fleet-kit-form [form]="tree" testid="refused" (save)="save()">
        <fleet-kit-field label="Name" [field]="tree.name">
          <fleet-kit-text-input [formField]="tree.name" testid="refused-name" ariaLabel="Name" />
        </fleet-kit-field>
      </fleet-kit-form>
    </fleet-kit-dialog>
  `,
})
class FormHost {
  closes = 0;
  refuse!: (on: 'field' | 'form') => void;
  protected readonly tree = form(signal({ name: 'first' }));

  protected async save(): Promise<void> {
    let namesField = false;
    await submit(this.tree, async () => {
      const on = await new Promise<'field' | 'form'>((resolve) => (this.refuse = resolve));
      namesField = on === 'field';
      return [{ kind: 'hub', fieldTree: namesField ? this.tree.name : this.tree, message: 'Refused.' }];
    });
    if (namesField) this.tree.name().focusBoundControl();
  }
}

/** A dialog whose footer disables its own plain buttons while it saves, with no `KitForm`. `release` lets them go
 * again unless `stays` is set. */
@Component({
  imports: [KitDialog, KitButton],
  template: `
    <fleet-kit-dialog [open]="true" ariaLabel="Footer dialog" testid="footer-dialog" (closed)="closes += 1">
      <p>{{ line() }}</p>
      <fleet-kit-button fleetKitDialogFooter testid="footer-cancel" [disabled]="busy()">Cancel</fleet-kit-button>
      <fleet-kit-button fleetKitDialogFooter testid="footer-save" [disabled]="busy()" (click)="busy.set(true)">Save</fleet-kit-button>
    </fleet-kit-dialog>
  `,
})
class FooterHost {
  closes = 0;
  protected readonly busy = signal(false);
  protected readonly line = signal('');

  release(stays = false): void {
    this.line.set('Refused.');
    this.busy.set(stays);
  }
}

describe('KitDialog focus after a refused save (web:shell-sweep)', () => {
  let root: HTMLElement;

  async function mount<T>(host: Type<T>) {
    await TestBed.configureTestingModule({ imports: [host], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(host);
    root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await settle();
    const el = <E extends HTMLElement = HTMLElement>(testid: string) => root.querySelector<E>(`[data-testid="${testid}"]`)!;
    return { fixture, host: fixture.componentInstance, el };
  }

  /** Lets the pending change detection, and the focus restore that follows it, run and paint. */
  async function settle(): Promise<void> {
    await new Promise((resolve) => setTimeout(resolve, 0));
    for (let i = 0; i < 2; i += 1) await new Promise((resolve) => requestAnimationFrame(resolve));
  }

  afterEach(() => root.remove());

  async function expectEscapeCloses(panel: HTMLElement, host: { closes: number }): Promise<void> {
    expect(document.activeElement, 'focus returns to the panel').toBe(panel);
    expect(getComputedStyle(panel).outlineStyle, 'the panel draws no focus ring').toBe('none');
    await userEvent.keyboard('{Escape}');
    expect(host.closes).toBe(1);
  }

  it('closes on Escape after a form-line refusal of a KitForm save', async () => {
    const { host, el } = await mount(FormHost);

    await userEvent.click(el('refused-save'));
    await settle();
    host.refuse('form');
    await settle();

    expect(root.textContent).toContain('Refused.');
    await expectEscapeCloses(el('form-dialog'), host);
  });

  it('leaves focus on the field a refusal names', async () => {
    const { host, el } = await mount(FormHost);

    await userEvent.click(el('refused-save'));
    await settle();
    host.refuse('field');
    await settle();

    expect(document.activeElement).toBe(el('refused-name'));
    await userEvent.keyboard('{Escape}');
    expect(host.closes).toBe(1);
  });

  it('does not pull back focus moved deliberately during the save', async () => {
    const { host, el } = await mount(FormHost);

    await userEvent.click(el('refused-save'));
    await settle();
    await userEvent.click(el('refused-name'));
    host.refuse('form');
    await settle();

    expect(document.activeElement).toBe(el('refused-name'));
  });

  it.each([
    { name: 'its buttons enabled again', stays: false },
    { name: 'every action still disabled', stays: true },
  ])('closes on Escape after a refusal in a footer of plain buttons, with $name', async ({ stays }) => {
    const { host, el } = await mount(FooterHost);

    await userEvent.click(el('footer-save').querySelector('button') ?? el('footer-save'));
    await settle();
    host.release(stays);
    await settle();

    await expectEscapeCloses(el('footer-dialog'), host);
  });
});
