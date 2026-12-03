import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitSelectList } from './kit-select-list';
import { KitSelectRow } from './kit-select-row';

@Component({
  selector: 'fleet-test-host',
  imports: [KitSelectList, KitSelectRow],
  template: `
    <div fleetKitSelectList selectionMode="explicit" [softDisabled]="false" [wrap]="false" focusMode="activedescendant" [value]="selected()" (valueChange)="opens.push($event)">
      <fleet-kit-select-row value="a" label="Row A" testid="row-a">Row A</fleet-kit-select-row>
      <fleet-kit-select-row value="b" label="Row B" bare ariaLabel="Open chunk ch_1">Row B</fleet-kit-select-row>
      <fleet-kit-select-row value="c" label="Row C" projectColor="amber" testid="row-c">Row C</fleet-kit-select-row>
    </div>
  `,
})
class TestHost {
  readonly selected = signal<string | null>(null);
  readonly opens: string[] = [];
}

describe('KitSelectRow', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [TestHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it('is an option carrying the projected content and testid on its host', async () => {
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    const row = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="row-a"]') as HTMLElement;

    expect(row.getAttribute('role')).toBe('option');
    expect(row.textContent).toContain('Row A');
    expect(row.querySelector('button')).toBeNull();
  });

  it('reflects the list value onto the row and emits on click', async () => {
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    const row = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="row-a"]') as HTMLElement;

    expect(row.classList.contains('selected')).toBe(false);
    fixture.componentInstance.selected.set('a');
    await fixture.whenStable();
    expect(row.classList.contains('selected')).toBe(true);
    expect(row.getAttribute('aria-selected')).toBe('true');

    row.click();
    await fixture.whenStable();
    expect(fixture.componentInstance.opens).toEqual(['a']);
  });

  it('toggles the bare class and forwards ariaLabel onto the host', async () => {
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    const rows = (fixture.nativeElement as HTMLElement).querySelectorAll('fleet-kit-select-row');

    expect(rows[0].classList.contains('bare')).toBe(false);
    expect(rows[0].hasAttribute('aria-label')).toBe(false);
    expect(rows[1].classList.contains('bare')).toBe(true);
    expect(rows[1].getAttribute('aria-label')).toBe('Open chunk ch_1');
  });

  it('marks the highlighted row, drawing its outline class on default rows only', async () => {
    const fixture = TestBed.createComponent(TestHost);
    fixture.componentInstance.selected.set('a');
    await fixture.whenStable();
    const rows = (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLElement>('fleet-kit-select-row');

    expect(rows[0].getAttribute('data-active')).toBe('true');
    expect(rows[0].querySelector('.row')!.classList.contains('highlighted')).toBe(true);
    fixture.componentInstance.selected.set('b');
    await fixture.whenStable();
    expect(rows[1].getAttribute('data-active')).toBe('true');
    expect(rows[1].querySelector('.row')!.classList.contains('highlighted')).toBe(false);
    expect(rows[0].querySelector('.row')!.classList.contains('highlighted')).toBe(false);
  });

  it('tints a row with a project colour and leaves other rows untinted', async () => {
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const tinted = root.querySelector('[data-testid="row-c"]') as HTMLElement;
    const plain = root.querySelector('[data-testid="row-a"]') as HTMLElement;

    expect(tinted.classList.contains('tinted')).toBe(true);
    expect(tinted.style.getPropertyValue('--project-tint')).toBe('var(--project-amber, var(--label-dim))');
    expect(plain.classList.contains('tinted')).toBe(false);
    expect(plain.style.getPropertyValue('--project-tint')).toBe('');
  });
});
