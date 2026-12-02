import { provideZonelessChangeDetection } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { settle } from 'fleet/testing';

import { NavSwitcher } from './nav-switcher';
import type { NavOption } from './nav-switcher.model';

const OPTIONS: readonly NavOption[] = [
  { id: null, label: 'All projects', color: null },
  { id: 'alpha', label: 'Alpha', color: 'teal' },
  { id: 'bravo', label: 'Bravo', color: 'amber' },
  { id: 'charlie', label: 'Charlie', color: 'violet' },
];

/** The panel is a CDK overlay on `document.body`, outside the fixture's own element. */
const inBody = <T extends HTMLElement = HTMLElement>(selector: string) => document.body.querySelector<T>(selector);
const row = (id: string) => inBody(`[data-testid="opt-${id}"]`);
const list = () => inBody('[data-testid="switcher-panel"] [role="listbox"]')!;
const key = (target: HTMLElement, name: string) =>
  target.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true }));
const activeId = () => document.body.querySelector('[data-testid="switcher-panel"] [data-active="true"]')?.getAttribute('data-testid');

describe('NavSwitcher', () => {
  let fixture: ComponentFixture<NavSwitcher>;
  let chosen: (string | null)[];

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [NavSwitcher],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    fixture = TestBed.createComponent(NavSwitcher);
    fixture.componentRef.setInput('label', 'Project');
    fixture.componentRef.setInput('testid', 'switcher');
    fixture.componentRef.setInput('optionTestid', 'opt-');
    fixture.componentRef.setInput('options', OPTIONS);
    fixture.componentRef.setInput('currentId', 'alpha');
    chosen = [];
    fixture.componentInstance.choose.subscribe((id) => chosen.push(id));
    document.body.appendChild(fixture.nativeElement);
    await settle(fixture);
  });
  afterEach(() => (fixture.nativeElement as HTMLElement).remove());

  const trigger = () => (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="switcher"]')!;
  async function open() {
    trigger().click();
    await settle(fixture);
  }

  it('names the current choice on a closed trigger, and renders no panel', () => {
    expect(trigger().getAttribute('aria-label')).toBe('Project: Alpha');
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
    expect(trigger().textContent).toContain('Alpha');
    expect(inBody('[data-testid="switcher-panel"]')).toBeNull();
  });

  it('opens a listbox of every choice, the current one selected and checked', async () => {
    await open();
    expect(trigger().getAttribute('aria-expanded')).toBe('true');
    expect(list().getAttribute('aria-label')).toBe('Project');
    expect(row('all')?.getAttribute('aria-selected')).toBe('false');
    expect(row('alpha')?.getAttribute('aria-selected')).toBe('true');
    expect(row('alpha')?.querySelector('.check')).not.toBeNull();
    expect(row('bravo')?.querySelector('.check')).toBeNull();
  });

  it('moves the highlight with the arrows, Home and End, and chooses it with Enter', async () => {
    await open();
    list().focus();
    await settle(fixture);
    expect(activeId()).toBe('opt-alpha');
    key(list(), 'ArrowDown');
    await settle(fixture);
    expect(activeId()).toBe('opt-bravo');
    key(list(), 'End');
    await settle(fixture);
    expect(activeId()).toBe('opt-charlie');
    key(list(), 'Home');
    await settle(fixture);
    expect(activeId()).toBe('opt-all');
    key(list(), 'ArrowDown');
    await settle(fixture);
    key(list(), 'ArrowDown');
    await settle(fixture);
    key(list(), 'Enter');
    await settle(fixture);
    expect(chosen).toEqual(['bravo']);
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
  });

  it('chooses on a click, and emits nothing for the current choice', async () => {
    await open();
    row('alpha')!.click();
    await settle(fixture);
    expect(chosen).toEqual([]);
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
    await open();
    row('all')!.click();
    await settle(fixture);
    expect(chosen).toEqual([null]);
  });

  it('closes on Escape and returns focus to the trigger', async () => {
    await open();
    list().focus();
    key(list(), 'Escape');
    await settle(fixture);
    expect(inBody('[data-testid="switcher-panel"]')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it('closes on a click outside', async () => {
    await open();
    document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
    document.body.click();
    await settle(fixture);
    expect(inBody('[data-testid="switcher-panel"]')).toBeNull();
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
  });

  it('filters the choices from the filter box, which opens focused, and chooses the first match on Enter', async () => {
    fixture.componentRef.setInput('filterable', true);
    await open();
    const input = inBody<HTMLInputElement>('[data-testid="switcher-panel"] input')!;
    expect(document.activeElement).toBe(input);
    expect(input.getAttribute('aria-label')).toBe('Filter projects');
    input.value = 'ar';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await settle(fixture);
    expect(row('charlie')).not.toBeNull();
    expect(row('alpha')).toBeNull();
    expect(row('bravo')).toBeNull();
    key(input, 'Enter');
    await settle(fixture);
    expect(chosen).toEqual(['charlie']);
  });

  it('hands focus from the filter box to the list on an arrow', async () => {
    fixture.componentRef.setInput('filterable', true);
    await open();
    key(inBody('[data-testid="switcher-panel"] input')!, 'ArrowDown');
    await settle(fixture);
    expect(document.activeElement).toBe(list());
  });

  it('shows only the mark on a compact trigger, keeping its name', async () => {
    fixture.componentRef.setInput('compact', true);
    await settle(fixture);
    expect(trigger().querySelector('.name')).toBeNull();
    expect(trigger().querySelector('fleet-kit-swatch')).not.toBeNull();
    expect(trigger().getAttribute('aria-label')).toBe('Project: Alpha');
  });

  it('renders a locked switcher as a plain box with no trigger', async () => {
    fixture.componentRef.setInput('locked', true);
    fixture.componentRef.setInput('mark', 'initial');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('button')).toBeNull();
    expect(el.querySelector('[data-testid="switcher-current"] .initial')?.textContent).toBe('A');
  });
});
