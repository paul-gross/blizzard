import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import type { Project } from '../../core/project.domain';
import { workSourceCard } from '../cards/record-cards.model';

import { ProjectRecordPanel, type ProjectUnlinkEvent } from './project-record-panel';
import { type ProjectTab, projectTabs } from './project-overview.model';
import type { ProjectLinkRowVm } from './projects.model';

const PROJECT: Project = {
  project_id: 'proj_b',
  slug: 'blizzard',
  name: 'Blizzard',
  description: 'The platform',
  color: 'teal',
  revision: 3,
  created_at: '2026-10-01T00:00:00Z',
};
const JIRA: ProjectLinkRowVm = {
  key: 'wsrc_j',
  name: 'jira',
  builtIn: false,
  revision: 2,
  branch: null,
  card: workSourceCard('jira', ['/setup', 'work-sources', 'wsrc_j'], undefined),
};

describe('ProjectRecordPanel', () => {
  async function mount(tab: ProjectTab = 'overview', canEdit = true, canEditLinks = canEdit) {
    await TestBed.configureTestingModule({
      imports: [ProjectRecordPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(ProjectRecordPanel);
    const set = (name: string, value: unknown) => fixture.componentRef.setInput(name, value);
    set('project', PROJECT);
    set('canEdit', canEdit);
    set('canEditLinks', canEditLinks);
    set('tabs', projectTabs(1, 0));
    set('tab', tab);
    set('sourceRows', [JIRA]);
    set('repositoryRows', []);
    set('servedLines', []);
    set('repositoriesState', 'empty');
    set('servedState', 'empty');
    set('revisions', []);
    set('revisionsState', 'empty');
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement, set };
  }

  const byTestid = (el: HTMLElement, testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);

  it('renders the record header and the overview from plain inputs', async () => {
    const { el } = await mount();
    expect(byTestid(el, 'admin-projects-detail')?.textContent).toContain('Blizzard');
    expect(byTestid(el, 'admin-projects-description')?.textContent).toContain('The platform');
    expect(byTestid(el, 'admin-projects-served-by')?.textContent).toContain('No runner serves this project.');
    expect(byTestid(el, 'admin-projects-color')?.textContent).toContain('teal');
    expect(byTestid(el, 'admin-projects-draws')).toBeNull();
    expect(byTestid(el, 'admin-projects-lands')).toBeNull();
  });

  it('sets the description off the name with a middle dot, and drops the dot with no description', async () => {
    const { fixture, el, set } = await mount();
    expect(byTestid(el, 'admin-projects-description')?.textContent).toBe(PROJECT.description);
    expect(el.querySelectorAll('fleet-kit-dot-join .sep').length).toBe(1);
    set('project', { ...PROJECT, description: '' });
    await fixture.whenStable();
    expect(el.querySelectorAll('fleet-kit-dot-join .sep').length).toBe(0);
    expect(byTestid(el, 'admin-projects-description')).toBeNull();
  });

  it('re-emits edit, tab, link and unlink', async () => {
    const { fixture, el } = await mount('sources');
    const seen: unknown[] = [];
    const panel = fixture.componentInstance;
    panel.edit.subscribe(() => seen.push('edit'));
    panel.tabChange.subscribe((tab) => seen.push(`tab:${tab}`));
    panel.link.subscribe((kind) => seen.push(`link:${kind}`));
    panel.unlink.subscribe((event: ProjectUnlinkEvent) => seen.push(`unlink:${event.kind}:${event.row.key}`));

    byTestid(el, 'admin-projects-edit')!.click();
    byTestid(el, 'admin-projects-sources-link')!.click();
    byTestid(el, 'admin-projects-sources-unlink-jira')!.click();
    byTestid(el, 'admin-projects-tab-repositories')!.click();
    await fixture.whenStable();

    expect(seen).toEqual(['edit', 'link:source', 'unlink:source:wsrc_j', 'tab:repositories']);
  });

  it('renders linked sources as cards whose name links to the work source', async () => {
    const { el } = await mount('sources');
    expect(byTestid(el, 'admin-projects-sources-card-jira')).not.toBeNull();
    expect(byTestid(el, 'admin-projects-sources-name-jira')?.getAttribute('href')).toBe('/setup/work-sources/wsrc_j');
    expect(el.querySelector('[data-testid="admin-projects-sources"] .explainer')).toBeNull();
  });

  it('disables the unlink of every row in the pending set', async () => {
    const { fixture, el, set } = await mount('sources');
    expect((byTestid(el, 'admin-projects-sources-unlink-jira') as HTMLButtonElement).disabled).toBe(false);
    set('pendingSourceKeys', new Set(['wsrc_j']));
    await fixture.whenStable();
    expect((byTestid(el, 'admin-projects-sources-unlink-jira') as HTMLButtonElement).disabled).toBe(true);
  });

  it('offers no write controls to a viewer who may not edit', async () => {
    const { el } = await mount('overview', false);
    expect(byTestid(el, 'admin-projects-edit')).toBeNull();
    expect(byTestid(el, 'admin-projects-color-open')).toBeNull();
  });

  it('gates the link controls on canEditLinks, apart from the project Edit', async () => {
    const { el } = await mount('sources', false, true);
    expect(byTestid(el, 'admin-projects-edit')).toBeNull();
    expect(byTestid(el, 'admin-projects-sources-link')).not.toBeNull();
    expect(byTestid(el, 'admin-projects-sources-unlink-jira')).not.toBeNull();
  });

  it('withholds the link controls without canEditLinks, keeping the project Edit', async () => {
    const { el } = await mount('sources', true, false);
    expect(byTestid(el, 'admin-projects-edit')).not.toBeNull();
    expect(byTestid(el, 'admin-projects-sources-link')).toBeNull();
    expect(byTestid(el, 'admin-projects-sources-unlink-jira')).toBeNull();
  });
});
