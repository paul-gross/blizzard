import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { settle } from 'fleet/testing';
import { DeliveryHistoryList } from './delivery-history-list';
import type { HistoryEntry } from './delivery-history.model';

const entry = (id: string, text: string, commit: string | null): HistoryEntry => ({
  id,
  at: '2026-07-13T00:00:00+00:00',
  when: '00:00',
  whenParts: { day: '', time: '00:00' },
  whenTitle: '',
  age: '1m',
  repos: [],
  text,
  commit,
  rawOutcome: null,
  tone: null,
  detail: null,
  logKey: null,
  transition: false,
  move: null,
});

describe('DeliveryHistoryList', () => {
  beforeEach(() => TestBed.configureTestingModule({ imports: [DeliveryHistoryList], providers: [provideZonelessChangeDetection(), provideRouter([])] }));

  async function texts(entries: readonly HistoryEntry[]) {
    const fixture = TestBed.createComponent(DeliveryHistoryList);
    fixture.componentRef.setInput('entries', entries);
    await settle(fixture);
    return [...(fixture.nativeElement as HTMLElement).querySelectorAll('.text')].map((el) => el.textContent);
  }

  it('separates a landing from its commit by a space in the text, and leaves an entry without one unpadded', async () => {
    expect(await texts([entry('a', 'landed', 'cb87ec7'), entry('b', 'opened PR', null)])).toEqual(['landed cb87ec7', 'opened PR']);
  });
});
