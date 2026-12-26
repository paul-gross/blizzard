import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';
import { MARK_SLOT } from './graph-box-sizing';
import { GraphDiagramNodeShape } from './graph-diagram-node-shape';
import type { LaidOutNode } from './graph-layout';

async function render(executor: string, extra: Partial<LaidOutNode> = {}): Promise<HTMLElement> {
  await TestBed.configureTestingModule({
    imports: [GraphDiagramNodeShape],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(GraphDiagramNodeShape);
  const node = { id: 'n1', name: 'build', executor, metaLines: [], x: 0, y: 0, width: 120, height: 60, ...extra } as unknown as LaidOutNode;
  fixture.componentRef.setInput('node', node);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('GraphDiagramNodeShape executor classes', () => {
  it('marks a hub node exec-hub', async () => {
    const el = await render('hub');
    expect(el.classList.contains('exec-hub')).toBe(true);
    expect(el.classList.contains('exec-runner')).toBe(false);
  });

  it('marks a runner node exec-runner', async () => {
    const el = await render('runner');
    expect(el.classList.contains('exec-runner')).toBe(true);
    expect(el.classList.contains('exec-hub')).toBe(false);
  });

  it('gives an undeclared executor neither class and its raw badge text', async () => {
    const el = await render('edge');
    expect(el.classList.contains('exec-hub')).toBe(false);
    expect(el.classList.contains('exec-runner')).toBe(false);
    expect(el.querySelector('[data-testid="graph-diagram-node-badge"]')?.textContent?.trim()).toBe('EDGE');
  });
});

describe('GraphDiagramNodeShape mark', () => {
  const x = (el: HTMLElement) => Number(el.querySelector('[data-testid="graph-diagram-node-name"]')?.getAttribute('x'));

  it("draws a marked node's mark ahead of its name, in the slot its box left", async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, node: new Map([['n1', { emoji: '🔨', iconUrl: null }]]) }) });
    const el = await render('runner', { marked: true });
    expect(el.querySelector('[data-testid="graph-diagram-node-mark"]')?.textContent?.trim()).toBe('🔨');
    expect(el.querySelector('[data-testid="graph-diagram-node-name"]')?.textContent?.trim()).toBe('build');
    expect(x(el)).toBe(14 + MARK_SLOT);
  });

  it('renders the node PNG in its mark slot', async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, node: new Map([['n1', { emoji: null, iconUrl: 'blob:build' }]]) }) });
    const el = await render('runner', { marked: true });
    expect(el.querySelector('[data-testid="graph-diagram-node-mark"] img')?.getAttribute('src')).toBe('blob:build');
  });

  it('leaves an unmarked node as it was', async () => {
    const el = await render('runner');
    expect(el.querySelector('[data-testid="graph-diagram-node-mark"]')).toBeNull();
    expect(x(el)).toBe(14);
  });
});
