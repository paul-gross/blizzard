import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitButton } from './kit-button';
import { KitJoinPart } from './kit-dot-join';
import { KitRecordHead } from './kit-record-head';

@Component({
  imports: [KitButton, KitJoinPart, KitRecordHead],
  template: `
    <fleet-kit-record-head [name]="name()" [level]="level()" [nameRole]="nameRole()">
      @if (full()) {
        <i fleetKitRecordLead class="swatch"></i>
      }
      @if (full()) {
        <ng-template fleetKitJoinPart><span class="p">nightly</span></ng-template>
      }
      @if (full()) {
        <ng-template fleetKitJoinPart><span class="p">enabled</span></ng-template>
      }
      <ng-container fleetKitRecordActions>
        @if (full()) {
          <fleet-kit-button testid="edit">Edit</fleet-kit-button>
          <fleet-kit-button testid="retire">Retire</fleet-kit-button>
        }
      </ng-container>
    </fleet-kit-record-head>
  `,
})
class Host {
  readonly name = signal('Nightly sweep');
  readonly level = signal<2 | 3>(3);
  readonly nameRole = signal<'name' | 'ref'>('name');
  readonly full = signal(true);
}

async function mount(setup: (host: Host) => void = () => undefined) {
  await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
  const fixture = TestBed.createComponent(Host);
  setup(fixture.componentInstance);
  await fixture.whenStable();
  return { fixture, host: fixture.componentInstance, el: fixture.nativeElement as HTMLElement };
}

const line = (el: HTMLElement) => el.querySelector('.line')!.textContent!.replace(/\u2060/g, '');

describe('KitRecordHead', () => {
  for (const level of [2, 3] as const) {
    it(`renders the name alone in an h${level} at level ${level}`, async () => {
      const { el } = await mount((host) => host.level.set(level));
      const headings = el.querySelectorAll('h1, h2, h3, h4, h5, h6');
      expect(headings).toHaveLength(1);
      expect(headings[0].tagName).toBe(`H${level}`);
      expect(headings[0].textContent).toBe('Nightly sweep');
      expect(headings[0].querySelector('[fleetKitRef]')).toBeNull();
    });
  }

  it('renders the name as a ref when its role is ref, still in the heading', async () => {
    const { el } = await mount((host) => {
      host.name.set('C-3YJ9');
      host.nameRole.set('ref');
    });
    expect(el.querySelector('h3')?.textContent).toBe('C-3YJ9');
    expect(el.querySelector('h3 > [fleetKitRef]')?.textContent).toBe('C-3YJ9');
  });

  it('puts one aria-hidden dot between the name and the first part and between each two parts', async () => {
    const { el } = await mount();
    expect(line(el)).toBe('Nightly sweep· nightly· enabled');
    const dots = Array.from(el.querySelectorAll('.dot'));
    expect(dots).toHaveLength(2);
    for (const dot of dots) expect(dot.getAttribute('aria-hidden')).toBe('true');
  });

  it('orders the lead, the name, the parts, then the actions', async () => {
    const { el } = await mount();
    const order = Array.from(el.querySelectorAll('.swatch, h3, .p, button')).map((n) => n.className === 'swatch' ? 'lead' : n.textContent!.trim());
    expect(order).toEqual(['lead', 'Nightly sweep', 'nightly', 'enabled', 'Edit', 'Retire']);
    expect(el.querySelectorAll('.actions button')).toHaveLength(2);
  });

  it('renders the name with no dot and empty slots when nothing else is given', async () => {
    const { el } = await mount((host) => host.full.set(false));
    expect(line(el)).toBe('Nightly sweep');
    expect(el.querySelector('.dot')).toBeNull();
    expect(el.querySelector('.lead')!.matches(':empty')).toBe(true);
    expect(el.querySelector('.actions')!.matches(':empty')).toBe(true);
  });

  it('follows its parts and actions as they come and go', async () => {
    const { fixture, host, el } = await mount();
    host.full.set(false);
    await fixture.whenStable();
    expect(line(el)).toBe('Nightly sweep');
    expect(el.querySelector('button')).toBeNull();
    host.full.set(true);
    await fixture.whenStable();
    expect(line(el)).toBe('Nightly sweep· nightly· enabled');
  });
});
