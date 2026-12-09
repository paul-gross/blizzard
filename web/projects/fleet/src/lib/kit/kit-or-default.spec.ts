import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitOrDefault } from './kit-or-default';

@Component({
  selector: 'fleet-test-host',
  imports: [KitOrDefault],
  template: `<fleet-kit-or-default defaultLabel="Use the default" (touch)="touches = touches + 1">
      <input aria-label="Value" />
    </fleet-kit-or-default>
    <button type="button" data-testid="outside">outside</button>`,
})
class TestHost {
  touches = 0;
}

describe('KitOrDefault focus', () => {
  async function mount() {
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(TestHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    return {
      host: fixture.componentInstance,
      input: root.querySelector<HTMLInputElement>('input')!,
      chip: root.querySelector<HTMLButtonElement>('fleet-kit-chip button')!,
      outside: root.querySelector<HTMLButtonElement>('[data-testid="outside"]')!,
    };
  }

  afterEach(() => (document.body.innerHTML = ''));

  it('touches nothing while focus moves between the projected control and the chip, and once on leaving', async () => {
    const { host, input, chip, outside } = await mount();

    input.focus();
    chip.focus();
    input.focus();
    expect(host.touches).toBe(0);
    outside.focus();
    expect(host.touches).toBe(1);
  });

  it('touches once when focus leaves from the chip', async () => {
    const { host, chip, outside } = await mount();

    chip.focus();
    outside.focus();
    expect(host.touches).toBe(1);
  });
});
