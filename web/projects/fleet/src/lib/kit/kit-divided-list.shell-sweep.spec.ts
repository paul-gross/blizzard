import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { page } from 'vitest/browser';

import { KitDividedItem, KitDividedList } from './kit-divided-list';

@Component({
  imports: [KitDividedItem, KitDividedList],
  template: `
    <fleet-kit-divided-list style="--kit-divided-list-gap: 4px; --kit-divided-list-inset-block: 0; --kit-divided-list-divider-style: none">
      <ng-template fleetKitDividedItem><div>First</div></ng-template>
      <ng-template fleetKitDividedItem><div>Second</div></ng-template>
    </fleet-kit-divided-list>
  `,
})
class Host {}

describe('KitDividedList gap shell sweep', () => {
  it.each([320, 1280])('places a gap between items but not at either end at %ipx', async (width) => {
    await page.viewport(width, 800);
    await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(Host);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      const list = root.querySelector('ul')!;
      const items = list.querySelectorAll('li');
      expect(items).toHaveLength(2);
      const outer = list.getBoundingClientRect();
      const first = items[0].getBoundingClientRect();
      const second = items[1].getBoundingClientRect();
      expect(first.top).toBe(outer.top);
      expect(second.top - first.bottom).toBe(4);
      expect(outer.bottom).toBe(second.bottom);
      expect(getComputedStyle(items[1]).borderTopWidth).toBe('0px');
    } finally {
      root.remove();
    }
  });
});
