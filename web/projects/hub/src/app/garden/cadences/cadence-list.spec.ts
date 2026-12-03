import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { compactRef } from 'fleet/core';

import { FleetCadenceList, type CadenceRowVm } from './cadence-list';

const ROWS: readonly CadenceRowVm[] = [
  { key: 'evening', id: 'cad_01HZX4Y7Q8R9S0T1V2W3X4Y5Z6', slug: 'evening', name: 'Evening sweep', retired: false, attentionCount: 2 },
  { key: 'off', id: 'cad_01HZX4Y7Q8R9S0T1V2W3X4Y5Z7', slug: 'off', name: 'off', retired: true, attentionCount: 0 },
];

describe('FleetCadenceList', () => {
  async function mount(inputs: { rows?: readonly CadenceRowVm[]; state?: 'loading' | 'error' | 'empty' | 'ready' } = {}) {
    await TestBed.configureTestingModule({
      imports: [FleetCadenceList],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetCadenceList);
    fixture.componentRef.setInput('rows', inputs.rows ?? ROWS);
    fixture.componentRef.setInput('state', inputs.state ?? 'ready');
    fixture.componentRef.setInput('selectedKey', 'evening');
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }


  it("marks a row with its project's labelled swatch and tint, and an unmarked row with neither", async () => {
    const rows = ROWS.map((row, i) => (i === 0 ? { ...row, project: { color: 'amber', name: 'Platform' } } : row));
    const { el } = await mount({ rows });

    const marked = el.querySelector('[data-testid="gardening-cadence-row-evening"]')!;
    expect(marked.querySelector('fleet-kit-swatch [role="img"]')?.getAttribute('aria-label')).toBe('Platform');
    expect(marked.classList.contains('tinted')).toBe(true);
    expect(el.querySelector('[data-testid="gardening-cadence-row-off"] fleet-kit-swatch')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-cadence-row-off"]')?.classList.contains('tinted')).toBe(false);
  });

  it('draws no swatch or tint on rows that carry no project', async () => {
    const { el } = await mount({});

    expect(el.querySelector('fleet-kit-swatch')).toBeNull();
    expect(el.querySelector('.tinted')).toBeNull();
  });

  it('renders each cadence as its name over its slug and its id\u2019s short ref', async () => {
    const { el } = await mount();

    const row = el.querySelector('[data-testid="gardening-cadence-row-evening"]')!;
    expect(row.querySelector('.cd-name')?.textContent?.trim()).toBe('Evening sweep');
    expect(row.querySelector('.cd-slug')?.textContent?.trim()).toBe('evening');
    const ref = el.querySelector('[data-testid="gardening-cadence-ref-evening"]')!;
    expect(ref.textContent?.trim()).toBe(compactRef(ROWS[0].id));
    expect(ref.getAttribute('title')).toBe(ROWS[0].id);
  });

  it('shows no rhythm, next moment, or counts on a row', async () => {
    const { el } = await mount();

    const row = el.querySelector('[data-testid="gardening-cadence-row-evening"]')!;
    expect(row.textContent).not.toContain('chore');
    expect(row.querySelector('fleet-when')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-cadence-rhythm-evening"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-cadence-counts-evening"]')).toBeNull();
  });

  it('badges attention and a retired cadence', async () => {
    const { el } = await mount();

    expect(el.querySelector('[data-testid="gardening-cadence-attention-evening"]')?.textContent).toContain('attention 2');
    expect(el.querySelector('[data-testid="gardening-cadence-attention-off"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-cadence-row-off"]')!.textContent).toContain('retired');
    expect(el.querySelector('[data-testid="gardening-cadence-row-evening"]')!.textContent).not.toContain('retired');
  });

  it('marks the route-backed selectedKey row as the selected option', async () => {
    const { el } = await mount();

    expect(
      el
        .querySelector('[data-testid="gardening-cadence-row-evening"]')
        ?.getAttribute('aria-selected'),
    ).toBe('true');
    expect(
      el
        .querySelector('[data-testid="gardening-cadence-row-off"]')
        ?.getAttribute('aria-selected'),
    ).toBe('false');
  });

  it('emits the picked slug', async () => {
    const { fixture, el } = await mount();
    const picked: string[] = [];
    fixture.componentInstance.cadencePick.subscribe((slug) => picked.push(slug));

    el.querySelector<HTMLElement>(
      '[data-testid="gardening-cadence-row-off"]',
    )!.click();
    await fixture.whenStable();

    expect(picked).toEqual(['off']);
  });

  it('emits the picked slug on Enter', async () => {
    const { fixture, el } = await mount();
    const picked: string[] = [];
    fixture.componentInstance.cadencePick.subscribe((slug) =>
      picked.push(slug),
    );

    const row = el.querySelector<HTMLElement>(
      '[data-testid="gardening-cadence-row-off"]',
    )!;
    // Highlight moves to the second row without opening it; Enter opens it.
    row.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }),
    );
    await fixture.whenStable();
    expect(picked).toEqual([]);
    row.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
    );
    await fixture.whenStable();

    expect(picked).toEqual(['off']);
  });

  it('renders the empty state with no cadence', async () => {
    const { el } = await mount({ rows: [], state: 'empty' });
    expect(el.querySelector('[data-testid="gardening-cadences-empty"]')?.textContent).toContain('No cadences kept yet.');
  });
});
