import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { SettingsHistoryView } from './settings-history-view';

describe('SettingsHistoryView', () => {
  it('renders newest-first changes in an ordered list, with pagination outside it', async () => {
    TestBed.configureTestingModule({ imports: [SettingsHistoryView], providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(SettingsHistoryView);
    fixture.componentRef.setInput('title', 'Host');
    fixture.componentRef.setInput('recordId', 'host');
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('changes', [
      { id: 2, revision: 2, op: 'edit', actor: 'a', door: 'page', at: '2026-01-01T00:00:00Z', diff: [] },
      { id: 1, revision: 1, op: 'create', actor: 'a', door: 'cli', at: '2026-01-01T00:00:00Z', diff: [] },
    ]);
    fixture.componentRef.setInput('hasNext', true);
    let loads = 0;
    fixture.componentInstance.loadMore.subscribe(() => loads++);
    fixture.detectChanges();
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const list = el.querySelector('ol[aria-label="History"]')!;
    expect(Array.from(list.querySelectorAll(':scope > li .rev')).map((rev) => rev.textContent?.trim())).toEqual(['revision 2', 'revision 1']);
    const more = el.querySelector<HTMLButtonElement>('[data-testid="settings-history-host-more"]')!;
    expect(list.contains(more)).toBe(false);
    more.click();
    expect(loads).toBe(1);
  });
});
