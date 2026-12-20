import { Component, TemplateRef, provideZonelessChangeDetection, signal, viewChild } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitDotJoin, KitJoinPart } from './kit-dot-join';

@Component({
  imports: [KitDotJoin, KitJoinPart],
  template: `
    <fleet-kit-dot-join data-testid="projected">
      <ng-template fleetKitJoinPart><span class="p">one</span></ng-template>
      @if (middle()) {
        <ng-template fleetKitJoinPart><span class="p">two</span></ng-template>
      }
      <ng-template fleetKitJoinPart><span class="p">three</span></ng-template>
    </fleet-kit-dot-join>
    <ng-template #x><span class="p">x</span></ng-template>
    <ng-template #y><span class="p">y</span></ng-template>
    <fleet-kit-dot-join data-testid="passed" [parts]="passed()">
      <ng-template fleetKitJoinPart><span class="p">ignored</span></ng-template>
    </fleet-kit-dot-join>
    <fleet-kit-dot-join oneLine data-testid="one-line">
      <ng-template fleetKitJoinPart><span class="p">one</span></ng-template>
      <ng-template fleetKitJoinPart><span class="p">two</span></ng-template>
    </fleet-kit-dot-join>
  `,
})
class Host {
  readonly middle = signal(true);
  readonly x = viewChild.required<TemplateRef<unknown>>('x');
  readonly y = viewChild.required<TemplateRef<unknown>>('y');
  readonly passed = signal<readonly TemplateRef<unknown>[] | null>(null);
}

async function mount() {
  await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
  const fixture = TestBed.createComponent(Host);
  await fixture.whenStable();
  return { fixture, host: fixture.componentInstance, el: fixture.nativeElement as HTMLElement };
}

/** Each part's text, and whether an aria-hidden dot follows it. */
function read(join: Element): { text: string; dot: boolean }[] {
  return Array.from(join.querySelectorAll(':scope > .part')).map((part) => {
    const dot = part.querySelector(':scope > .dot');
    if (dot) expect(dot.getAttribute('aria-hidden')).toBe('true');
    return { text: part.querySelector('.p')!.textContent!, dot: dot !== null && dot.textContent === '·' };
  });
}

describe('KitDotJoin', () => {
  it('puts an aria-hidden dot after every projected part but the last', async () => {
    const { el } = await mount();
    expect(read(el.querySelector('[data-testid="projected"]')!)).toEqual([
      { text: 'one', dot: true },
      { text: 'two', dot: true },
      { text: 'three', dot: false },
    ]);
  });

  it('drops a conditional part and its dot', async () => {
    const { fixture, host, el } = await mount();
    host.middle.set(false);
    await fixture.whenStable();
    expect(read(el.querySelector('[data-testid="projected"]')!)).toEqual([
      { text: 'one', dot: true },
      { text: 'three', dot: false },
    ]);
  });

  it('renders parts passed through the input in place of projected ones', async () => {
    const { fixture, host, el } = await mount();
    host.passed.set([host.x(), host.y()]);
    await fixture.whenStable();
    expect(read(el.querySelector('[data-testid="passed"]')!)).toEqual([
      { text: 'x', dot: true },
      { text: 'y', dot: false },
    ]);
  });

  it('joins one line the same way, marked for its layout', async () => {
    const { el } = await mount();
    const join = el.querySelector('[data-testid="one-line"]')!;
    expect(join.classList).toContain('one-line');
    expect(el.querySelector('[data-testid="projected"]')!.classList).not.toContain('one-line');
    expect(read(join)).toEqual([
      { text: 'one', dot: true },
      { text: 'two', dot: false },
    ]);
  });

  it('renders one part with no dot', async () => {
    const { fixture, host, el } = await mount();
    host.passed.set([host.x()]);
    await fixture.whenStable();
    const join = el.querySelector('[data-testid="passed"]')!;
    expect(read(join)).toEqual([{ text: 'x', dot: false }]);
    expect(join.querySelector('.dot')).toBeNull();
  });
});
