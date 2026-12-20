import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitDividedItem, KitDividedList } from './kit-divided-list';

@Component({
  imports: [KitDividedList, KitDividedItem],
  template: `
    <fleet-kit-divided-list [label]="label()" [ordered]="ordered()">
      @for (row of rows(); track row.key) {
        <ng-template fleetKitDividedItem [label]="row.key === 'a' ? itemLabel() : null">
          <input [attr.data-testid]="'in-' + row.key" [value]="row.text" />
        </ng-template>
      }
      @if (withTail()) {
        <ng-template fleetKitDividedItem><span data-testid="tail">tail</span></ng-template>
      }
    </fleet-kit-divided-list>
  `,
})
class Host {
  readonly label = signal<string | null>('Fields');
  readonly ordered = signal(false);
  readonly itemLabel = signal<string | null>(null);
  readonly rows = signal([
    { key: 'a', text: 'alpha' },
    { key: 'b', text: 'beta' },
  ]);
  readonly withTail = signal(false);
}

async function mount() {
  await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
  const fixture = TestBed.createComponent(Host);
  await fixture.whenStable();
  return { fixture, host: fixture.componentInstance, el: fixture.nativeElement as HTMLElement };
}

describe('KitDividedList', () => {
  it('renders a ul of li items named by the label, with no explicit role', async () => {
    const { el } = await mount();
    const ul = el.querySelector('ul')!;
    expect(ul.getAttribute('aria-label')).toBe('Fields');
    expect(ul.hasAttribute('role')).toBe(false);
    const items = ul.querySelectorAll(':scope > li');
    expect(items.length).toBe(2);
    expect(items[0].querySelector('[data-testid="in-a"]')).not.toBeNull();
    for (const li of Array.from(items)) expect(li.hasAttribute('role')).toBe(false);
  });

  it('omits the accessible name when the label is null', async () => {
    const { fixture, host, el } = await mount();
    host.label.set(null);
    await fixture.whenStable();
    expect(el.querySelector('ul')!.hasAttribute('aria-label')).toBe(false);
  });

  it('renders a named ordered list with an optionally named item', async () => {
    const { fixture, host, el } = await mount();
    host.ordered.set(true);
    host.itemLabel.set('First field');
    await fixture.whenStable();
    const ol = el.querySelector('ol')!;
    expect(el.querySelector('ul')).toBeNull();
    expect(ol.getAttribute('aria-label')).toBe('Fields');
    const items = ol.querySelectorAll(':scope > li');
    expect(items.length).toBe(2);
    expect(items[0].getAttribute('aria-label')).toBe('First field');
    expect(items[1].hasAttribute('aria-label')).toBe(false);
    host.itemLabel.set(null);
    await fixture.whenStable();
    expect(items[0].hasAttribute('aria-label')).toBe(false);
  });

  it('renders nothing when it has no items', async () => {
    const { fixture, host, el } = await mount();
    host.rows.set([]);
    await fixture.whenStable();
    expect(el.querySelector('fleet-kit-divided-list')!.children.length).toBe(0);
  });

  it('renders conditional items in template order', async () => {
    const { fixture, host, el } = await mount();
    host.withTail.set(true);
    await fixture.whenStable();
    const items = el.querySelectorAll('li');
    expect(items.length).toBe(3);
    expect(items[2].querySelector('[data-testid="tail"]')).not.toBeNull();
  });

  it.each([false, true])("keeps an item's element and focus across a data change (ordered: %s)", async (ordered) => {
    const { fixture, host, el } = await mount();
    host.ordered.set(ordered);
    await fixture.whenStable();
    document.body.appendChild(el);
    try {
      const input = el.querySelector<HTMLInputElement>('[data-testid="in-a"]')!;
      input.focus();
      host.rows.set([
        { key: 'z', text: 'zeta' },
        { key: 'a', text: 'alpha 2' },
        { key: 'b', text: 'beta' },
      ]);
      host.withTail.set(true);
      await fixture.whenStable();
      const after = el.querySelector<HTMLInputElement>('[data-testid="in-a"]')!;
      expect(after).toBe(input);
      expect(document.activeElement).toBe(input);
      expect(after.value).toBe('alpha 2');
      expect(el.querySelectorAll('li').length).toBe(4);
    } finally {
      el.remove();
    }
  });
});
