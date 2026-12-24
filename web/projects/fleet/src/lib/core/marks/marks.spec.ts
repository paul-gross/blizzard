import { provideZonelessChangeDetection, signal, type Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { FLEET_MARKS, type FleetMarks, NO_FLEET_MARKS } from './fleet-marks';
import { MarkedName } from './marked-name';
import { MarkedNames } from './marked-names';
import { MarkedRunner } from './marked-runner';
import { namePart } from './name-part';

const one = (id: string, emoji: string) => new Map([[id, { emoji, iconUrl: null }]]);

const ALL: FleetMarks = {
  ...NO_FLEET_MARKS,
  graph: one('gr_1', '📦'),
  node: one('nd_1', '🔨'),
  runner: one('rn_1', '🤖'),
  runnerHost: one('rn_1', '🏠'),
};

const STEP = [
  namePart('graph', 'gr_1', 'adv-dwf'),
  { text: '/' },
  namePart('node', 'nd_1', 'build'),
  { text: ' · ' },
  namePart('runnerHost', 'rn_1', 'xps'),
  { text: '/' },
  namePart('runner', 'rn_1', 'r-claude'),
];

async function render<T>(type: Type<T>, inputs: Record<string, unknown>, marks?: FleetMarks) {
  TestBed.configureTestingModule({
    imports: [type],
    providers: [provideZonelessChangeDetection(), ...(marks ? [{ provide: FLEET_MARKS, useValue: signal(marks) }] : [])],
  });
  const fixture = TestBed.createComponent(type);
  for (const [name, value] of Object.entries(inputs)) fixture.componentRef.setInput(name, value);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('MarkedNames', () => {
  it('reads as plain text where the app provides no marks', async () => {
    expect((await render(MarkedNames, { parts: STEP })).textContent).toBe('adv-dwf/build · xps/r-claude');
  });

  it('puts every mark in its name\'s place, keeping the separators and the full names', async () => {
    const el = await render(MarkedNames, { parts: STEP }, ALL);
    expect(el.textContent).toBe('📦/🔨 · 🏠/🤖');
    expect([...el.querySelectorAll('[role="img"]')].map((mark) => mark.getAttribute('aria-label'))).toEqual(['adv-dwf', 'build', 'xps', 'r-claude']);
  });

  it.each([
    ['graph', 'adv-dwf/🔨 · 🏠/🤖'],
    ['node', '📦/build · 🏠/🤖'],
    ['runnerHost', '📦/🔨 · xps/🤖'],
    ['runner', '📦/🔨 · 🏠/r-claude'],
  ] as const)('falls back to the name of an unmarked %s alone', async (owner, text) => {
    const el = await render(MarkedNames, { parts: STEP }, { ...ALL, [owner]: new Map() });
    expect(el.textContent).toBe(text);
  });

  it('keeps the names with their marks beside them', async () => {
    const el = await render(MarkedNames, { parts: STEP, beside: true }, ALL);
    expect(el.textContent).toBe('📦adv-dwf/🔨build · 🏠xps/🤖r-claude');
  });
});

describe('MarkedName', () => {
  it('draws the mark beside the name, and the name alone for an unknown owner', async () => {
    expect((await render(MarkedName, { owner: 'graph', ownerId: 'gr_1', name: 'adv-dwf' }, ALL)).textContent).toBe('📦adv-dwf');
    TestBed.resetTestingModule();
    expect((await render(MarkedName, { owner: 'graph', ownerId: null, name: 'adv-dwf' }, ALL)).textContent).toBe('adv-dwf');
  });
});

describe('MarkedRunner', () => {
  it('marks the host and the runner independently', async () => {
    const el = await render(MarkedRunner, { runnerId: 'rn_1', name: 'r-claude', host: 'xps' }, { ...ALL, runner: new Map() });
    expect(el.textContent).toBe('🏠/r-claude');
  });

  it('draws no separator without a host', async () => {
    const el = await render(MarkedRunner, { runnerId: 'rn_1', name: 'r-claude' }, ALL);
    expect(el.textContent).toBe('🤖');
    expect(el.querySelector('.r-sep')).toBeNull();
  });
});
