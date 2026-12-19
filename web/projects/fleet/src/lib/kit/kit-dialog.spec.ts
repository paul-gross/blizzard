import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';

import { KitDialog } from './kit-dialog';

@Component({
  imports: [KitDialog],
  template: `
    <fleet-kit-dialog [open]="isOpen()" [width]="width()" [dismissOnScrim]="dismissOnScrim" ariaLabel="Test dialog" testid="test-dialog" (closed)="closes += 1">
      <span fleetKitDialogHeader data-testid="header-content">Header</span>
      <p data-testid="body-content">Body content</p>
      <button fleetKitDialogFooter data-testid="footer-content" type="button">Footer</button>
    </fleet-kit-dialog>
  `,
})
class Host {
  readonly isOpen = signal(false);
  readonly width = signal<'narrow' | 'form' | 'wide'>('narrow');
  dismissOnScrim = false;
  closes = 0;
}

describe('KitDialog', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [Host],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it('selects the class for each named width', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.isOpen.set(true);
    for (const width of ['narrow', 'form', 'wide'] as const) {
      fixture.componentInstance.width.set(width);
      await fixture.whenStable();
      const panel = fixture.nativeElement.querySelector('[data-testid="test-dialog"]') as HTMLElement;
      expect(panel.classList.contains(`panel--${width}`)).toBe(true);
      expect([...panel.classList].filter((name) => name.startsWith('panel--'))).toEqual([`panel--${width}`]);
    }
  });

  it('renders nothing while closed', async () => {
    const fixture = TestBed.createComponent(Host);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="test-dialog"]')).toBeNull();
  });

  it('renders the header, body, and footer projections once open, with the dialog ARIA contract', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.isOpen.set(true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const panel = el.querySelector('[data-testid="test-dialog"]');
    expect(panel).not.toBeNull();
    expect(panel!.getAttribute('role')).toBe('dialog');
    expect(panel!.getAttribute('aria-modal')).toBe('true');
    expect(panel!.getAttribute('aria-label')).toBe('Test dialog');
    expect(el.querySelector('[data-testid="header-content"]')?.textContent).toBe('Header');
    expect(el.querySelector('[data-testid="body-content"]')?.textContent).toBe('Body content');
    expect(el.querySelector('[data-testid="footer-content"]')?.textContent).toBe('Footer');
  });

  it('stays open on a scrim click or a click inside the panel — only Escape or the consumer closes it', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.isOpen.set(true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="body-content"]')!.click();
    el.querySelector<HTMLElement>('.scrim')!.click();
    await fixture.whenStable();

    expect(fixture.componentInstance.closes).toBe(0);
    expect(el.querySelector('[data-testid="test-dialog"]')).not.toBeNull();
  });

  it('emits closed on Escape', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.isOpen.set(true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('.scrim')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await fixture.whenStable();

    expect(fixture.componentInstance.closes).toBe(1);
  });

  it('never closes itself — the open input still reflects the caller unless it flips it', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.isOpen.set(true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('.scrim')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await fixture.whenStable();

    expect(fixture.componentInstance.closes).toBe(1);
    expect(fixture.componentInstance.isOpen()).toBe(true);
    expect(el.querySelector('[data-testid="test-dialog"]')).not.toBeNull();
  });

  describe('focus dropped to <body>', () => {
    async function mountFocused() {
      const fixture = TestBed.createComponent(Host);
      const el = fixture.nativeElement as HTMLElement;
      document.body.appendChild(el);
      fixture.componentInstance.isOpen.set(true);
      await fixture.whenStable();
      const footer = el.querySelector<HTMLElement>('[data-testid="footer-content"]')!;
      footer.focus();
      /** Any change detection pass, as a save's refusal brings one. */
      const render = async () => {
        fixture.componentRef.changeDetectorRef.markForCheck();
        await fixture.whenStable();
      };
      return { fixture, el, footer, render };
    }

    afterEach(() => document.body.replaceChildren());

    it('returns to the panel on the next render', async () => {
      const { el, footer, render } = await mountFocused();
      footer.blur();
      await render();

      expect(document.activeElement).toBe(el.querySelector('[data-testid="test-dialog"]'));
    });

    it('is left alone when it moved to another element instead', async () => {
      const { render } = await mountFocused();
      const outside = document.body.appendChild(document.createElement('button'));
      outside.focus();
      await render();
      expect(document.activeElement).toBe(outside);

      outside.blur();
      await render();
      expect(document.activeElement).toBe(document.body);
    });

    it('watches the document’s focus only while open', async () => {
      const added = vi.spyOn(document, 'addEventListener');
      const removed = vi.spyOn(document, 'removeEventListener');
      const focusin = (spy: typeof added | typeof removed) => spy.mock.calls.filter(([type]) => type === 'focusin');
      const fixture = TestBed.createComponent(Host);
      await fixture.whenStable();
      expect(focusin(added)).toHaveLength(0);

      fixture.componentInstance.isOpen.set(true);
      await fixture.whenStable();
      const listener = focusin(added)[0][1];

      fixture.componentInstance.isOpen.set(false);
      await fixture.whenStable();
      expect(focusin(removed).map(([, removedListener]) => removedListener)).toContain(listener);
      vi.restoreAllMocks();
    });

    it('stays on <body> once the dialog is closed', async () => {
      const { fixture, footer, render } = await mountFocused();
      footer.blur();
      fixture.componentInstance.isOpen.set(false);
      await render();

      expect(document.activeElement).toBe(document.body);
    });
  });

  describe('with dismissOnScrim', () => {
    /** A press that goes down on `down` and whose click lands on `click` — a browser fires the click on the
     * nearest common ancestor of where the press started and ended. */
    function press(down: HTMLElement, click: HTMLElement): void {
      down.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
      click.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    }

    async function mountOpen() {
      const fixture = TestBed.createComponent(Host);
      fixture.componentInstance.isOpen.set(true);
      fixture.componentInstance.dismissOnScrim = true;
      await fixture.whenStable();
      const el = fixture.nativeElement as HTMLElement;
      return { fixture, scrim: el.querySelector<HTMLElement>('.scrim')!, body: el.querySelector<HTMLElement>('[data-testid="body-content"]')! };
    }

    it('emits closed for a press that starts and ends on the scrim', async () => {
      const { fixture, scrim } = await mountOpen();
      press(scrim, scrim);
      expect(fixture.componentInstance.closes).toBe(1);
    });

    it('stays open for a click inside the panel', async () => {
      const { fixture, body } = await mountOpen();
      press(body, body);
      expect(fixture.componentInstance.closes).toBe(0);
    });

    it('stays open for a press that starts inside the panel and is dragged out onto the scrim', async () => {
      const { fixture, scrim, body } = await mountOpen();
      press(body, scrim);
      expect(fixture.componentInstance.closes).toBe(0);
    });

    it('still emits closed on Escape', async () => {
      const { fixture, scrim } = await mountOpen();
      scrim.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      expect(fixture.componentInstance.closes).toBe(1);
    });
  });
});
