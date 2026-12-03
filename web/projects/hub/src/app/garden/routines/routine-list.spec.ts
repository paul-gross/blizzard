import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { FleetRoutineList, type RoutineListRowVm } from './routine-list';

const ROWS: readonly RoutineListRowVm[] = [
  {
    key: 'nightly',
    routineId: 'rtn_01ABCDEFGHJKMNPQRSTVWXYZ0123',
    slug: 'nightly',
    name: 'Nightly sweep',
    graphName: 'garden-routine',
    blocked: false,
    retired: false,
    kept: false,
  },
  {
    key: 'weekly-audit',
    routineId: 'rtn_01FEDCBAZYXWVUTSRQPNMKJHG9876',
    slug: 'weekly-audit',
    name: 'Weekly audit',
    graphName: 'architecture',
    blocked: true,
    retired: false,
    kept: true,
  },
];

describe('FleetRoutineList', () => {
  async function mount(inputs: {
    rows?: readonly RoutineListRowVm[];
    state?: 'loading' | 'error' | 'empty' | 'ready';
    selectedKey?: string | null;
  }) {
    await TestBed.configureTestingModule({
      imports: [FleetRoutineList],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRoutineList);
    fixture.componentRef.setInput('rows', inputs.rows ?? ROWS);
    fixture.componentRef.setInput('state', inputs.state ?? 'ready');
    fixture.componentRef.setInput('selectedKey', inputs.selectedKey ?? null);
    await fixture.whenStable();
    return fixture;
  }


  it("marks a row with its project's labelled swatch and tint, and an unmarked row with neither", async () => {
    const rows = ROWS.map((row, i) => (i === 0 ? { ...row, project: { color: 'amber', name: 'Platform' } } : row));
    const el = (await mount({ rows })).nativeElement as HTMLElement;

    const marked = el.querySelector('[data-testid="gardening-routine-row-nightly"]')!;
    expect(marked.querySelector('fleet-kit-swatch [role="img"]')?.getAttribute('aria-label')).toBe('Platform');
    expect(marked.classList.contains('tinted')).toBe(true);
    expect(el.querySelector('[data-testid="gardening-routine-row-weekly-audit"] fleet-kit-swatch')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-routine-row-weekly-audit"]')?.classList.contains('tinted')).toBe(false);
  });

  it('draws no swatch or tint on rows that carry no project', async () => {
    const el = (await mount({})).nativeElement as HTMLElement;

    expect(el.querySelector('fleet-kit-swatch')).toBeNull();
    expect(el.querySelector('.tinted')).toBeNull();
  });

  it('renders every routine with its display name and graph, keyed by its slug', async () => {
    const fixture = await mount({});
    const el = fixture.nativeElement as HTMLElement;

    const row = el.querySelector('[data-testid="gardening-routine-row-nightly"]');
    expect(row?.querySelector('.rt-name')?.textContent).toBe('Nightly sweep');
    expect(row?.textContent).toContain('graph garden-routine');
    expect(row?.querySelector('[data-testid="gardening-routine-cadence"]')?.textContent).toBe('manual');
    const kept = el.querySelector('[data-testid="gardening-routine-row-weekly-audit"]');
    expect(kept?.querySelector('[data-testid="gardening-routine-cadence"]')?.textContent).toBe('cadence');
  });

  it('labels a row neither cadence nor manual while its kept state is unread', async () => {
    const fixture = await mount({ rows: ROWS.map((r) => ({ ...r, kept: null })) });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelectorAll('[data-testid="gardening-routine-row-nightly"]').length).toBe(1);
    expect(el.querySelector('[data-testid="gardening-routine-cadence"]')).toBeNull();
  });

  it('renders the routine id as a compact ref, right-aligned, with the full id as its title', async () => {
    const fixture = await mount({});
    const el = fixture.nativeElement as HTMLElement;

    // `.rt-ref` is the ref's own right-alignment rule (`routine-list.css`'s
    // `margin-left: auto`, the trailing-element pattern `chunk-timeline-
    // selection.css`'s `.line2 .ts` already uses).
    const ref = el.querySelector('[data-testid="gardening-routine-row-nightly"] .rt-ref');
    expect(ref?.textContent).toBe('RTN-0123');
    expect(ref?.getAttribute('title')).toBe('rtn_01ABCDEFGHJKMNPQRSTVWXYZ0123');
  });

  it('marks a blocked routine distinctly from an unblocked one', async () => {
    const fixture = await mount({});
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-row-nightly"]')?.textContent).not.toContain('blocked');
    expect(el.querySelector('[data-testid="gardening-routine-row-weekly-audit"]')?.textContent).toContain('blocked');
  });

  it('marks a retired routine distinctly from an enabled one', async () => {
    const fixture = await mount({
      rows: [
        { key: 'nightly', routineId: 'rtn_01ABCDEFGHJKMNPQRSTVWXYZ0123', slug: 'nightly', name: 'Nightly sweep', graphName: 'garden-routine', blocked: false, retired: false, kept: false },
        { key: 'weekly-audit', routineId: 'rtn_01FEDCBAZYXWVUTSRQPNMKJHG9876', slug: 'weekly-audit', name: 'Weekly audit', graphName: 'architecture', blocked: false, retired: true, kept: false },
      ],
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routine-row-nightly"]')?.textContent).not.toContain('retired');
    expect(el.querySelector('[data-testid="gardening-routine-row-weekly-audit"]')?.textContent).toContain('retired');
  });

  it('reflects selectedKey onto the matching row only', async () => {
    const fixture = await mount({ selectedKey: 'nightly' });
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="gardening-routine-row-nightly"]')?.classList.contains('selected'),
    ).toBe(true);
    expect(
      el.querySelector('[data-testid="gardening-routine-row-weekly-audit"]')?.classList.contains('selected'),
    ).toBe(false);
  });

  it('emits routinePick with the routine slug on a row click', async () => {
    const fixture = await mount({});
    const el = fixture.nativeElement as HTMLElement;
    let emitted: string | undefined;
    fixture.componentInstance.routinePick.subscribe((slug) => (emitted = slug));

    el.querySelector<HTMLElement>(
      '[data-testid="gardening-routine-row-weekly-audit"]',
    )!.click();
    await fixture.whenStable();

    expect(emitted).toBe('weekly-audit');
  });

  it('emits routinePick with the routine slug on Enter', async () => {
    const fixture = await mount({});
    const el = fixture.nativeElement as HTMLElement;
    let emitted: string | undefined;
    fixture.componentInstance.routinePick.subscribe((slug) => (emitted = slug));

    const row = el.querySelector<HTMLElement>(
      '[data-testid="gardening-routine-row-weekly-audit"]',
    )!;
    // Highlight moves to the second row without opening it; Enter opens it.
    row.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }),
    );
    await fixture.whenStable();
    expect(emitted).toBeUndefined();
    row.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
    );
    await fixture.whenStable();

    expect(emitted).toBe('weekly-audit');
  });

  it('shows the empty state when there are no routines', async () => {
    const fixture = await mount({ rows: [], state: 'empty' });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-routines-empty"]')).toBeTruthy();
  });
});
