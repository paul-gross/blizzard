import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { KitMarkValue } from './kit-mark';
import { KitMarkedName } from './kit-marked-name';

const IMAGE =
  'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" width="20" height="20"%3E%3Ccircle cx="10" cy="10" r="10"/%3E%3C/svg%3E';

@Component({
  imports: [KitMarkedName],
  template: `<p style="margin: 0; font: 16px/24px monospace" [style.width.px]="width()">held by <fleet-kit-marked-name
    name="signoff" [mark]="mark()" [beside]="beside()" /><span data-testid="next">/x</span></p>`,
})
class Host {
  readonly width = signal(400);
  readonly mark = signal<KitMarkValue>({ emoji: '🤖', iconUrl: null });
  readonly beside = signal(true);
}

describe('KitMarkedName layout shell sweep', () => {
  async function mount(set: (host: Host) => void) {
    await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(Host);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    set(fixture.componentInstance);
    await fixture.whenStable();
    return { fixture, root, drawn: () => root.querySelector<HTMLElement>('span.mark span.mark, img.mark')!.getBoundingClientRect() };
  }

  it('never breaks a line between a mark and the name it is beside', async () => {
    const { fixture, root, drawn } = await mount(() => undefined);
    const name = root.querySelector('fleet-kit-marked-name > span:last-child')!.firstChild!;
    const range = document.createRange();
    range.selectNodeContents(name);
    for (let width = 80; width <= 240; width += 4) {
      fixture.componentInstance.width.set(width);
      await fixture.whenStable();
      const first = range.getClientRects()[0];
      expect(Math.abs(first.top + first.height / 2 - (drawn().top + drawn().height / 2)), `split at ${width}px`).toBeLessThan(12);
    }
  });

  it('gives an emoji its own width, clear of the text after it', async () => {
    const { root, drawn } = await mount((host) => host.beside.set(false));
    const mark = root.querySelector<HTMLElement>('span.mark span.mark')!;
    expect(mark.scrollWidth).toBeLessThanOrEqual(Math.ceil(drawn().width));
    expect(root.querySelector('[data-testid="next"]')!.getBoundingClientRect().left).toBeGreaterThanOrEqual(drawn().right - 0.5);
  });

  it('centres an image on its line, without growing the line', async () => {
    const { fixture, root, drawn } = await mount((host) => {
      host.beside.set(false);
      host.mark.set({ emoji: null, iconUrl: IMAGE });
    });
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(root.querySelector('fleet-kit-marked-name.alone')).toBeTruthy();
    });
    const line = root.querySelector('p')!.getBoundingClientRect();
    expect(line.height).toBe(24);
    expect(Math.abs(drawn().top + drawn().height / 2 - (line.top + 12))).toBeLessThanOrEqual(1);
  });
});
