import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { page, userEvent } from 'vitest/browser';

import { KitSelect } from './kit-select';
import type { KitSelectOption } from './kit-select';

@Component({
  imports: [KitSelect],
  template: `
    <fleet-kit-select
      ariaLabel="Class filter"
      [options]="options"
      [value]="selected"
      (valueChange)="selected = $event"
      (touch)="touches = touches + 1"
    />
    <button type="button" class="after">after</button>
  `,
})
class SelectHost {
  options: KitSelectOption[] = [{ value: 'all', label: 'All classes' }, ...Array.from({ length: 40 }, (_, i) => ({
    value: `class-${i}`,
    label: `Finding class ${i}`,
  }))];
  selected = 'all';
  touches = 0;
}

describe('KitSelect popup shell sweep', () => {
  it('keeps long-list options full height and scrolls to keyboard-focused choices', async () => {
    await page.viewport(390, 800);
    await TestBed.configureTestingModule({
      imports: [SelectHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    const root = fixture.nativeElement as HTMLElement;
    const previousSelected = document.documentElement.style.getPropertyValue('--c-selected');
    document.documentElement.style.setProperty('--c-selected', 'rgb(1, 123, 234)');
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      root.querySelector<HTMLButtonElement>('button')!.click();
      await fixture.whenStable();
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const popup = document.body.querySelector<HTMLElement>('[role="listbox"]')!;
      const options = [...popup.querySelectorAll<HTMLElement>('[role="option"]')];
      expect(options).toHaveLength(41);
      expect(getComputedStyle(options[0]).color).toBe('rgb(1, 123, 234)');
      expect(popup.clientHeight).toBeLessThanOrEqual(320);
      expect(popup.scrollHeight).toBeGreaterThan(popup.clientHeight);
      const heights = options.map((option) => option.getBoundingClientRect().height);
      expect(Math.min(...heights)).toBeGreaterThan(20);
      expect(Math.max(...heights) - Math.min(...heights)).toBeLessThan(1);

      for (let i = 0; i < options.length - 1; i += 1) {
        document.activeElement?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', keyCode: 40, bubbles: true }));
      }
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(document.activeElement).toBe(options.at(-1));
      expect(popup.scrollTop).toBeGreaterThan(0);
      expect(options.at(-1)!.getBoundingClientRect().bottom).toBeLessThanOrEqual(popup.getBoundingClientRect().bottom);
    } finally {
      document.documentElement.style.setProperty('--c-selected', previousSelected);
      fixture.destroy();
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it('leaves a short list at natural height without scrolling', async () => {
    await TestBed.configureTestingModule({
      imports: [SelectHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    fixture.componentInstance.options = fixture.componentInstance.options.slice(0, 3);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      root.querySelector<HTMLButtonElement>('button')!.click();
      await fixture.whenStable();
      const popup = document.body.querySelector<HTMLElement>('[role="listbox"]')!;
      expect(popup.scrollHeight).toBe(popup.clientHeight);
      expect(popup.clientHeight).toBeLessThan(320);
    } finally {
      fixture.destroy();
      root.remove();
    }
  });

  it('renders disabled options distinctly and keeps a keyboard focus target at phone width', async () => {
    await page.viewport(390, 800);
    await TestBed.configureTestingModule({ imports: [SelectHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    fixture.componentInstance.options = [
      { value: 'all', label: 'All classes', disabled: true },
      { value: 'active', label: 'Active classes' },
    ];
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      root.querySelector<HTMLButtonElement>('button')!.click();
      await fixture.whenStable();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const options = document.body.querySelectorAll<HTMLElement>('[role="option"]');
      expect(options[0].getAttribute('aria-disabled')).toBe('true');
      expect(getComputedStyle(options[0]).opacity).toBe('0.5');
      expect(document.activeElement).toBe(options[1]);
      expect(options[1].getBoundingClientRect().right).toBeLessThanOrEqual(390);
    } finally {
      fixture.destroy();
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it('keeps a labelled swatch in the open list and on the trigger at phone width, without overflow', async () => {
    await page.viewport(390, 800);
    await TestBed.configureTestingModule({ imports: [SelectHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    fixture.componentInstance.options = [
      { value: 'all', label: 'All classes' },
      { value: 'a', label: 'Gardening', swatchColor: '#336699', swatchLabel: 'Project One' },
    ];
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const trigger = root.querySelector<HTMLButtonElement>('button')!;
      expect(trigger.querySelector('fleet-kit-swatch')).toBeNull();
      trigger.click();
      await fixture.whenStable();
      const options = document.body.querySelectorAll<HTMLElement>('[role="option"]');
      expect(options[0].querySelector('fleet-kit-swatch')).toBeNull();
      const swatch = options[1].querySelector<HTMLElement>('[role="img"][aria-label="Project One"]')!;
      const box = swatch.getBoundingClientRect();
      expect(box.width).toBe(10);
      expect(box.right).toBeLessThanOrEqual(options[1].getBoundingClientRect().right);
      expect(swatch.getBoundingClientRect().top).toBeGreaterThanOrEqual(options[1].getBoundingClientRect().top);
      expect(swatch.getBoundingClientRect().bottom).toBeLessThanOrEqual(options[1].getBoundingClientRect().bottom);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);

      options[1].click();
      await fixture.whenStable();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const chosen = trigger.querySelector<HTMLElement>('[role="img"][aria-label="Project One"]')!;
      expect(chosen.getBoundingClientRect().width).toBe(10);
      expect(trigger.getBoundingClientRect().right).toBeLessThanOrEqual(390);
    } finally {
      fixture.destroy();
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it('opens, searches and picks on real keys, returns focus to the trigger, and touches once on Tab away', async () => {
    await TestBed.configureTestingModule({ imports: [SelectHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    fixture.componentInstance.options = [
      { value: 'all', label: 'All classes' },
      { value: 'drift', label: 'Drift' },
      { value: 'gap', label: 'Gap' },
    ];
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const trigger = root.querySelector<HTMLButtonElement>('button')!;
      trigger.focus();
      await userEvent.keyboard('{Enter}');
      await vi.waitFor(() => expect(document.activeElement?.getAttribute('data-value')).toBe('all'));

      await userEvent.keyboard('g');
      await vi.waitFor(() => expect(document.activeElement?.getAttribute('data-value')).toBe('gap'));
      await userEvent.keyboard('{Enter}');
      await fixture.whenStable();

      expect(fixture.componentInstance.selected).toBe('gap');
      expect(document.body.querySelector('[role="listbox"]')).toBeNull();
      expect(document.activeElement).toBe(trigger);
      expect(fixture.componentInstance.touches).toBe(0);

      await userEvent.tab();
      expect(document.activeElement).toBe(root.querySelector('.after'));
      expect(fixture.componentInstance.touches).toBe(1);
    } finally {
      fixture.destroy();
      root.remove();
    }
  });

  it('closes the open popup on a real Tab, moving past the trigger and touching once, with nothing after it to take focus', async () => {
    await TestBed.configureTestingModule({ imports: [SelectHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(SelectHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const trigger = root.querySelector<HTMLButtonElement>('button')!;
      const after = root.querySelector<HTMLButtonElement>('.after')!;
      const openByKey = async () => {
        trigger.focus();
        await userEvent.keyboard('{Enter}');
        await vi.waitFor(() => expect(document.activeElement?.getAttribute('data-value')).toBe('all'));
      };

      await openByKey();
      await userEvent.tab();
      expect(document.body.querySelector('[role="listbox"]')).toBeNull();
      expect(document.activeElement).toBe(after);
      expect(fixture.componentInstance.touches).toBe(1);

      // With no following control, the popup is next in Tab order: focus must not pass back through it.
      after.remove();
      await openByKey();
      const entered: Element[] = [];
      const record = (event: Event) => entered.push(event.target as Element);
      document.addEventListener('focusin', record, true);
      await userEvent.tab();
      document.removeEventListener('focusin', record, true);
      expect(entered.filter((el) => el.getAttribute('role') === 'option')).toEqual([]);
      expect(document.body.querySelector('[role="listbox"]')).toBeNull();
      expect(document.activeElement).not.toBe(trigger);
      expect(fixture.componentInstance.touches).toBe(2);
    } finally {
      fixture.destroy();
      root.remove();
    }
  });
});
