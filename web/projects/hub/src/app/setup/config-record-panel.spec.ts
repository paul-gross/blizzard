import type { CommandHint } from 'fleet/core';
import { Component, provideZonelessChangeDetection } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import type { ConfigActionsVm } from './config-actions.model';
import type { RevisionRowVm } from '../core/config-history/config-history.model';
import { ConfigRecordPanel, type ConfigRecordVm } from './config-record-panel';

const SECRET: ConfigRecordVm = {
  name: 'gh-blizzard',
  badges: [],
  facts: [{ label: 'Replaced by', value: 'pgross' }],
  revision: 3,
  note: null,
  links: {
    links: [
      { kind: 'repository', recordKind: 'repository', key: 'blizzard', name: 'blizzard', route: ['/setup', 'repositories', 'blizzard'] },
      { kind: 'repository', recordKind: 'repository', key: 'web', name: 'web', route: ['/setup', 'repositories', 'web'] },
      { kind: 'work source', recordKind: 'work_source', key: 'jira', name: 'jira', route: ['/setup', 'work-sources', 'jira'] },
    ],
    emptyText: 'Nothing refers to this secret.',
  },
  hasHistory: true,
};
const UNLINKED: ConfigRecordVm = { ...SECRET, name: 'gh-spare', links: { links: [], emptyText: 'Nothing refers to this secret.' } };
const BUILT_IN: ConfigRecordVm = {
  name: 'hub',
  badges: [{ label: 'built-in', tone: 'spawning' }],
  facts: [],
  revision: null,
  note: 'not configurable',
  links: null,
  hasHistory: false,
  locked: {
    reason: "The built-in hub source can't be changed.",
    tabs: [{ id: 'revisions', label: 'Revisions', prose: 'It has no revisions.' }],
  },
};
const REVISIONS: readonly RevisionRowVm[] = [
  { id: 4, revision: 3, op: 'replace', fields: '', at: '2026-01-03T00:00:00Z', actor: 'ana', door: 'board' },
  { id: 1, revision: 1, op: 'create', fields: '', at: '2026-01-01T00:00:00Z', actor: 'pgross', door: 'cli' },
];
const WRITE: ConfigActionsVm = { edit: true, replace: false, lifecycle: 'retire', retireBlocked: null };

/** Projects a header action into the panel, as the detail pages do. */
@Component({
  imports: [ConfigRecordPanel],
  template: `
    <app-config-record-panel [vm]="vm" state="ready" emptyText="Pick a secret." testidPrefix="sec">
      <span recordHeaderActions data-testid="projected">Check</span>
    </app-config-record-panel>
  `,
})
class ProjectingHost {
  vm: ConfigRecordVm = SECRET;
}

describe('ConfigRecordPanel', () => {
  let fixture: ComponentFixture<ConfigRecordPanel>;

  async function mount(
    vm: ConfigRecordVm | null,
    extra: { cliCommand?: readonly CommandHint[] | null; state?: 'ready' | 'empty'; actions?: ConfigActionsVm | null } = {},
  ) {
    await TestBed.configureTestingModule({
      imports: [ConfigRecordPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    fixture = TestBed.createComponent(ConfigRecordPanel);
    fixture.componentRef.setInput('vm', vm);
    fixture.componentRef.setInput('state', extra.state ?? 'ready');
    fixture.componentRef.setInput('lastChange', { revision: 3, at: '2026-01-03T00:00:00Z', actor: 'ana', door: 'board' });
    fixture.componentRef.setInput('revisions', REVISIONS);
    fixture.componentRef.setInput('revisionsState', 'ready');
    fixture.componentRef.setInput('cliCommand', extra.cliCommand ?? null);
    fixture.componentRef.setInput('actions', extra.actions ?? null);
    fixture.componentRef.setInput('emptyText', 'Pick a secret.');
    fixture.componentRef.setInput('testidPrefix', 'sec');
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  async function choose(el: HTMLElement, testid: string): Promise<void> {
    el.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click();
    await fixture.whenStable();
  }

  const tabLabels = (el: HTMLElement) =>
    [...el.querySelectorAll('[data-testid^="sec-tab-"]')].map((tab) => tab.getAttribute('data-testid'));

  it('renders the fields and the revision with its last actor and door on Overview', async () => {
    const el = await mount(SECRET);
    expect(el.querySelector('[data-testid="sec-facts"]')?.textContent).toContain('pgross');
    const revision = el.querySelector('[data-testid="sec-revision"]')?.textContent?.replace(/\s+/g, ' ');
    expect(revision).toContain('r3');
    expect(revision).toContain('by ana via board');
    expect(el.querySelector('[data-testid="sec-revisions"]')).toBeNull();
  });

  it('gives each linked kind its own tab, and lists the revisions on their own tab', async () => {
    const el = await mount(SECRET);
    expect(tabLabels(el)).toEqual(['sec-tab-overview', 'sec-tab-linked-repository', 'sec-tab-linked-work-source', 'sec-tab-revisions']);
    expect(el.querySelector('[data-testid="sec-tab-linked-repository"]')?.textContent).toContain('Linked repositories');

    await choose(el, 'sec-tab-revisions');
    expect(el.querySelectorAll('[data-testid="sec-revisions"] ul > li')).toHaveLength(2);
  });

  it('renders each link as its card, named and routed', async () => {
    const el = await mount(SECRET);
    await choose(el, 'sec-tab-linked-repository');
    const link = el.querySelector<HTMLAnchorElement>('[data-testid="sec-links"] a');
    expect(link?.textContent).toBe('blizzard');
    expect(link?.getAttribute('href')).toBe('/setup/repositories/blizzard');
    expect(el.querySelector('[data-testid="sec-link-card-repository-web"]')).not.toBeNull();
  });

  it('shows the empty copy on one tab when nothing links', async () => {
    const el = await mount(UNLINKED);
    await choose(el, 'sec-tab-linked');
    expect(el.querySelector('[data-testid="sec-links-empty"]')?.textContent).toContain('Nothing refers to this secret.');
  });

  it('returns to Overview when another record opens', async () => {
    const el = await mount(SECRET);
    await choose(el, 'sec-tab-revisions');
    fixture.componentRef.setInput('vm', { ...SECRET, name: 'gh-other' });
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="sec-revisions"]')).toBeNull();
    expect(el.querySelector('[data-testid="sec-facts"]')).not.toBeNull();
  });

  it('shows the CLI command only when given one', async () => {
    expect((await mount(SECRET)).querySelector('[data-testid="sec-cli"]')).toBeNull();
    TestBed.resetTestingModule();
    const el = await mount(SECRET, {
      cliCommand: [{ label: 'Change it with', command: 'winter hub secret set gh-blizzard', runnable: true, needs: [] }],
    });
    expect(el.querySelector('[data-testid="sec-cli"]')?.textContent).toContain('winter hub secret set gh-blizzard');
  });

  it('offers the write controls it is given', async () => {
    const el = await mount(SECRET, { actions: WRITE });
    expect(el.querySelector('[data-testid="sec-edit"]')?.hasAttribute('disabled')).toBe(false);
    expect(el.querySelector('[data-testid="sec-retire"]')).not.toBeNull();
  });

  it('locks a built-in record: badged, disabled controls with the reason, and prose tabs only', async () => {
    const el = await mount(BUILT_IN, { actions: WRITE });
    expect(el.textContent).toContain('built-in');
    expect(el.querySelector('[data-testid="sec-revision"]')).toBeNull();
    for (const id of ['sec-edit', 'sec-retire']) {
      const control = el.querySelector(`[data-testid="${id}"]`)!;
      expect(control.hasAttribute('disabled')).toBe(true);
      expect(control.parentElement?.closest('[title]')?.getAttribute('title')).toBe("The built-in hub source can't be changed.");
    }
    expect(tabLabels(el)).toEqual(['sec-tab-overview', 'sec-tab-revisions']);

    await choose(el, 'sec-tab-revisions');
    expect(el.querySelector('[data-testid="sec-revisions-prose"]')?.textContent).toBe('It has no revisions.');
    expect(el.querySelector('[data-testid="sec-revisions"]')).toBeNull();
  });

  it('projects header actions beside its own', async () => {
    await TestBed.configureTestingModule({
      imports: [ProjectingHost],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const host = TestBed.createComponent(ProjectingHost);
    await host.whenStable();
    const el = host.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="sec-actions"] [data-testid="projected"]')).not.toBeNull();
  });

  it('renders the rest copy with nothing selected', async () => {
    const el = await mount(null, { state: 'empty' });
    expect(el.querySelector('[data-testid="sec-detail-empty"]')?.textContent).toContain('Pick a secret.');
  });
});
