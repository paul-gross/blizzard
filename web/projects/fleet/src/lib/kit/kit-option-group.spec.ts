import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitOption } from './kit-option';
import { KitOptionGroup } from './kit-option-group';

@Component({
  selector: 'fleet-test-host',
  imports: [KitOptionGroup, KitOption],
  template: `<fleet-kit-option-group ariaLabel="Mode" (touch)="touches = touches + 1">
      <fleet-kit-option value="a">A</fleet-kit-option>
      <fleet-kit-option value="b">B</fleet-kit-option>
    </fleet-kit-option-group>
    <button type="button">outside</button>`,
})
class TestHost {
  touches = 0;
}

describe('KitOptionGroup focus', () => {
  afterEach(() => (document.body.innerHTML = ''));

  it('touches nothing while focus moves between its radios, and once on leaving', async () => {
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(TestHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    const [first, second] = root.querySelectorAll<HTMLInputElement>('input');

    first.focus();
    second.focus();
    first.focus();
    expect(fixture.componentInstance.touches).toBe(0);
    root.querySelector<HTMLButtonElement>('button')!.focus();
    expect(fixture.componentInstance.touches).toBe(1);
  });
});
