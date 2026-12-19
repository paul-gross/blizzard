import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { ConfigFieldDiff } from './config-field-diff';

describe('ConfigFieldDiff', () => {
  async function rowTexts(created: boolean): Promise<string[]> {
    TestBed.configureTestingModule({ imports: [ConfigFieldDiff], providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(ConfigFieldDiff);
    fixture.componentRef.setInput('rows', [
      { field: 'base_branch', old: 'master', new: 'main' },
      { field: 'web_base', old: '—', new: 'https://github.com' },
    ]);
    fixture.componentRef.setInput('created', created);
    fixture.componentRef.setInput('testid', 'diff');
    await fixture.whenStable();
    const rows = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('[data-testid="diff"] li'));
    return rows.map((row) => Array.from(row.children).map((cell) => cell.textContent).join(' | '));
  }

  it('renders one old → new row per field', async () => {
    expect(await rowTexts(false)).toEqual(['base_branch | master → main', 'web_base | — → https://github.com']);
  });

  it('renders only the new values of a created record', async () => {
    expect(await rowTexts(true)).toEqual(['base_branch | main', 'web_base | https://github.com']);
  });
});
