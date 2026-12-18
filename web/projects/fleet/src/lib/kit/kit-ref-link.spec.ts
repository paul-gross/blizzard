import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';

import { KitLink } from './kit-link';
import { KitRef } from './kit-ref';

@Component({
  selector: 'fleet-test-host',
  imports: [KitLink, KitRef],
  template: `
    <span fleetKitRef data-testid="span-ref">C-3YJ9</span>
    <a fleetKitRef href="#ref" data-testid="anchor-ref">F-1RJ1</a>
    <a fleetKitLink href="#link" data-testid="anchor-link">Nightly sweep</a>
    <span fleetKitLink data-testid="span-link">not a link</span>
    <a href="#bare" data-testid="bare">bare</a>
  `,
})
class TestHost {}

describe('KitRef and KitLink', () => {
  async function render() {
    await TestBed.configureTestingModule({ imports: [TestHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    return fixture;
  }

  it('attaches a ref to a span and to an anchor', async () => {
    const refs = (await render()).debugElement.queryAll(By.directive(KitRef));
    expect(refs.map((ref) => ref.attributes['data-testid'])).toEqual(['span-ref', 'anchor-ref']);
  });

  it('attaches a link to an anchor only', async () => {
    const links = (await render()).debugElement.queryAll(By.directive(KitLink));
    expect(links.map((link) => link.attributes['data-testid'])).toEqual(['anchor-link']);
  });

  it('projects the text of the element it sits on', async () => {
    const el = (await render()).nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="span-ref"]')?.textContent).toBe('C-3YJ9');
    expect(el.querySelector('[data-testid="anchor-link"]')?.textContent).toBe('Nightly sweep');
  });
});
