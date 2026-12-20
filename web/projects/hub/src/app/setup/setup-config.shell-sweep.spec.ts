import { Injector, provideZonelessChangeDetection, signal } from '@angular/core';
import { form, required, schema } from '@angular/forms/signals';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { page } from 'vitest/browser';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import type { Urgency } from 'fleet/core';

import type { ConfigActionsVm } from './config-actions.model';
import { cliChangeCommand } from './config-cli.model';
import { ConfigMaster } from './config-master';
import { ConfigFieldTreeDialog } from './config-field-tree-dialog';
import type { RevisionRowVm } from '../core/config-history/config-history.model';
import { ConfigFieldDiff } from '../core/config-history/config-field-diff';
import { ConfigRevisions } from '../core/config-history/config-revisions';
import { ConfigRecordPanel, type ConfigRecordVm } from './config-record-panel';
import { SECRET_CREATE_FIELD_VIEWS } from './secrets/secrets.model';
import { secretCreateRules } from './secrets/secret.form';
import type { SecretCreateDraft } from './secrets/secret.domain';
import { UrgenciesList } from './urgencies/urgencies-list';
import { UrgencyDetailView } from './urgencies/urgency-detail-view';
import { EMPTY_URGENCY_DRAFT, type UrgencyDraft } from './urgencies/urgency.domain';
import { urgencyCreateRules } from './urgencies/urgency.form';
import { urgencyCliCommand, urgencyRecordVm } from './urgencies/urgency-detail.model';

/**
 * The Setup config surfaces' real-render proof (the tooled half of
 * `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method): a desktop
 * detail carries its write controls, a phone's carries none and names the CLI command
 * instead, and neither overflows horizontally — a real CSS layout claim jsdom cannot
 * make. The container decides which of the two a width gets
 * (`config-actions.model.ts`, unit-tested); this proves what each renders.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because
 * it needs `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const LONG_NAME = 'a-very-long-secret-name-that-should-wrap-rather-than-overflow-its-detail-panel';
const VM: ConfigRecordVm = {
  name: LONG_NAME,
  badges: [{ label: 'unused', tone: 'waiting' }],
  facts: [
    { label: 'Value', value: '•••••••• write-only, never shown' },
    { label: 'Replaced by', value: 'pgross' },
  ],
  revision: 3,
  note: null,
  links: {
    links: [{ kind: 'repository', recordKind: 'repository', key: LONG_NAME, name: LONG_NAME, route: ['/setup', 'repositories', LONG_NAME] }],
    emptyText: 'Nothing refers to this secret.',
  },
  hasHistory: false,
};
const ACTIONS: ConfigActionsVm = { edit: false, replace: true, lifecycle: 'retire', retireBlocked: null };
const TARGET = { hubUrl: 'https://hub.example.invalid', tenantId: 'ten_01KZ0000000000000000000000' };
const CLI = cliChangeCommand('secret', LONG_NAME, TARGET);
const WRITE_IDS = ['sec-edit', 'sec-replace', 'sec-retire', 'sec-enable'];
const REVISIONS: readonly RevisionRowVm[] = ['create', 'retire', 'enable'].map((op, index) => ({
  id: index + 1,
  revision: index + 1,
  op,
  fields: op === 'create' ? 'description: A long urgency description for a newly created record' : '',
  at: '2026-01-01T12:00:00Z',
  actor: 'a-very-long-actor-name-that-must-wrap-without-squeezing-the-description',
  door: 'cli',
  created: op === 'create',
  changes: [{ field: 'subscription_slot_cap', old: LONG_NAME, new: LONG_NAME }],
}));
const URGENCY: Urgency = {
  id: 'u1', slug: LONG_NAME, name: LONG_NAME, color: 'red', emoji: '🔥', icon: null,
  retired: false, default: false, revision: 2, openChunks: 3, place: 0, createdAt: '', createdBy: 'operator',
  retireRefusal: null,
};

async function mountUrgenciesList() {
  await TestBed.configureTestingModule({
    imports: [UrgenciesList],
    providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
  }).compileComponents();
  const fixture = TestBed.createComponent(UrgenciesList);
  fixture.componentRef.setInput('commandTarget', TARGET);
  fixture.componentRef.setInput('canEdit', false);
  fixture.componentRef.setInput('mobile', true);
  fixture.componentRef.setInput('pending', false);
  fixture.componentRef.setInput(
    'createForm',
    form(signal<UrgencyDraft>({ ...EMPTY_URGENCY_DRAFT }), urgencyCreateRules, { injector: TestBed.inject(Injector) }),
  );
  fixture.componentRef.setInput('lifecycle', 'active');
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('rows', [URGENCY, { ...URGENCY, id: 'u2', emoji: null, slug: 'unmarked' }]);
  await fixture.whenStable();
  return fixture;
}

async function mountUrgencyDetail(retired: boolean) {
  await TestBed.configureTestingModule({
    imports: [UrgencyDetailView],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(UrgencyDetailView);
  const record: Urgency = { ...URGENCY, retired, retireRefusal: retired ? null : 'in_use' };
  fixture.componentRef.setInput('vm', urgencyRecordVm(record));
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('changesState', 'ready');
  fixture.componentRef.setInput('cli', urgencyCliCommand('mobile', record, TARGET));
  fixture.componentRef.setInput('destinationOptions', []);
  await fixture.whenStable();
  return fixture;
}

async function mountPanel(write: boolean) {
  await TestBed.configureTestingModule({
    imports: [ConfigRecordPanel],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(ConfigRecordPanel);
  fixture.componentRef.setInput('vm', { ...VM, hasHistory: true });
  fixture.componentRef.setInput('revisions', REVISIONS);
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('revisionsState', 'ready');
  fixture.componentRef.setInput('emptyText', 'Pick a secret.');
  fixture.componentRef.setInput('testidPrefix', 'sec');
  fixture.componentRef.setInput('actions', write ? ACTIONS : null);
  fixture.componentRef.setInput('cliCommand', write ? null : [CLI]);
  await fixture.whenStable();
  return fixture;
}

async function mountFieldDiff(created: boolean) {
  await TestBed.configureTestingModule({
    imports: [ConfigFieldDiff],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(ConfigFieldDiff);
  fixture.componentRef.setInput('rows', [{
    field: 'transcripts.runner_daily_rate_max_bytes',
    old: '1048576',
    new: '2097152',
  }]);
  fixture.componentRef.setInput('created', created);
  await fixture.whenStable();
  return fixture;
}

async function mountMaster(canCreate: boolean) {
  await TestBed.configureTestingModule({
    imports: [ConfigMaster],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(ConfigMaster);
  fixture.componentRef.setInput('paneId', 'admin-sweep');
  fixture.componentRef.setInput('listCaption', 'Secrets');
  fixture.componentRef.setInput('filter', 'active');
  fixture.componentRef.setInput('rows', [
    { key: LONG_NAME, title: LONG_NAME, sub: ['3 references'], badges: [], revision: 3, retired: false },
  ]);
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('emptyText', 'No secrets.');
  fixture.componentRef.setInput('backLabel', 'Secrets');
  fixture.componentRef.setInput('testidPrefix', 'sec');
  fixture.componentRef.setInput('canCreate', canCreate);
  await fixture.whenStable();
  return fixture;
}

interface ForgePickDraft {
  forge: string;
}

const forgePickRules = schema<ForgePickDraft>((p) => required(p.forge, { message: 'A forge is required' }));

async function mountForgeForm() {
  await TestBed.configureTestingModule({
    imports: [ConfigFieldTreeDialog], providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(ConfigFieldTreeDialog<ForgePickDraft>);
  const draft = form(signal<ForgePickDraft>({ forge: '' }), forgePickRules, { injector: TestBed.inject(Injector) });
  fixture.componentRef.setInput('heading', 'New repository');
  fixture.componentRef.setInput('mode', 'create');
  fixture.componentRef.setInput('form', draft);
  fixture.componentRef.setInput('fields', [
    { key: 'forge', label: 'Forge', kind: 'select', options: [
      { value: 'frg_github', label: 'github · GitHub Enterprise with a long display name' },
    ] },
  ]);
  fixture.componentRef.setInput('submitLabel', 'Create');
  fixture.componentRef.setInput('testidPrefix', 'forge-form');
  await fixture.whenStable();
  return fixture;
}

const PEM = '-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo\n-----END RSA PRIVATE KEY-----\n';

async function mountSecretForm() {
  await TestBed.configureTestingModule({
    imports: [ConfigFieldTreeDialog], providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(ConfigFieldTreeDialog<SecretCreateDraft>);
  const draft = form(signal<SecretCreateDraft>({ name: 'app-key', value: PEM }), secretCreateRules, {
    injector: TestBed.inject(Injector),
  });
  fixture.componentRef.setInput('heading', 'New secret');
  fixture.componentRef.setInput('mode', 'create');
  fixture.componentRef.setInput('form', draft);
  fixture.componentRef.setInput('fields', SECRET_CREATE_FIELD_VIEWS);
  fixture.componentRef.setInput('submitLabel', 'Create');
  fixture.componentRef.setInput('testidPrefix', 'secret-form');
  await fixture.whenStable();
  return fixture;
}

async function sweep(
  width: number,
  body: (root: HTMLElement) => Promise<void> | void,
  make: () => Promise<{ nativeElement: HTMLElement; whenStable(): Promise<unknown> }>,
) {
  const pageErrors: string[] = [];
  const onError = (e: ErrorEvent) => pageErrors.push(e.message);
  const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
  window.addEventListener('error', onError);
  window.addEventListener('unhandledrejection', onRejection);

  const fixture = await make();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await fixture.whenStable();
  try {
    await page.viewport(width, 900);
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await body(root);
  } finally {
    root.remove();
    window.removeEventListener('error', onError);
    window.removeEventListener('unhandledrejection', onRejection);
  }
  expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
}

async function chooseTab(root: HTMLElement, testid: string): Promise<void> {
  root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click();
  await new Promise((resolve) => requestAnimationFrame(resolve));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const has = (root: HTMLElement, id: string) => root.querySelector(`[data-testid="${id}"]`) !== null;

function expectNoOverflow(root: HTMLElement, id: string, width: number) {
  const el = root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
  expect(el, id).not.toBeNull();
  expect(
    el.scrollWidth,
    `${id} overflows horizontally at ${width}px (${el.scrollWidth} > ${el.clientWidth})`,
  ).toBeLessThanOrEqual(el.clientWidth);
}

describe('Setup config surfaces shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('divides revision history without end borders at %ipx', async (width) => {
    await page.viewport(width, 800);
    await TestBed.configureTestingModule({
      imports: [ConfigRevisions],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(ConfigRevisions);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('testidPrefix', 'config');
    fixture.componentRef.setInput('rows', [2, 1].map((revision) => ({
      id: revision, revision, op: 'update', fields: 'name', at: '2026-01-01T00:00:00Z',
      actor: 'operator', door: 'cli',
    })));
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const items = root.querySelectorAll<HTMLElement>('fleet-kit-divided-list > ul > li');
      expect(items).toHaveLength(2);
      for (const [index, item] of [...items].entries()) {
        expect(getComputedStyle(item).borderTopWidth).toBe(index === 0 ? '0px' : '1px');
        expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        expect(item.getBoundingClientRect().right).toBeLessThanOrEqual(root.getBoundingClientRect().right + 1);
      }
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
    }
  });
  it.each([1280, 390, 320])('field diffs at %ipx: long labels and values remain readable', async (width) => {
    for (const created of [false, true]) {
      await sweep(width, (root) => {
        root.style.width = `${width === 1280 ? 600 : width - 85}px`;
        root.style.lineHeight = '20px';
        const diff = root.querySelector<HTMLElement>('.diff')!;
        const field = root.querySelector<HTMLElement>('.field')!;
        const value = root.querySelector<HTMLElement>('.val')!;
        expect(field.textContent).toBe('transcripts.runner_daily_rate_max_bytes');
        expect(value.textContent).toContain('2097152');
        expect(value.textContent?.includes('1048576')).toBe(!created);
        for (const el of [root, diff, field, value]) {
          expect(el.scrollWidth, `${el.className} overflows at ${width}px`).toBeLessThanOrEqual(el.clientWidth);
        }
        const box = diff.getBoundingClientRect();
        for (const el of [field, value, ...root.querySelectorAll<HTMLElement>('.old, .arrow, .new')]) {
          const rect = el.getBoundingClientRect();
          expect(rect.width).toBeGreaterThan(0);
          expect(rect.left).toBeGreaterThanOrEqual(box.left);
          expect(rect.right).toBeLessThanOrEqual(box.right + 1);
        }
        expect(field.getBoundingClientRect().height).toBeLessThanOrEqual(4 * parseFloat(getComputedStyle(field).lineHeight));
        expect(value.getBoundingClientRect().width).toBeGreaterThan(50);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
      }, () => mountFieldDiff(created));
      TestBed.resetTestingModule();
    }
  });
  it.each([390, 320])('urgency list at %ipx: swatches, names and CLI guidance without write controls or overflow', async (width) => {
    await sweep(width, (root) => {
      expect(has(root, 'admin-urgencies-new')).toBe(false);
      expect(root.querySelector('[data-testid^="admin-urgencies-grip-"]')).toBeNull();
      const hints = root.querySelector<HTMLElement>('[data-testid="admin-urgencies-cli"]')!;
      for (const command of ['urgency create', 'settings set default_urgency', 'urgency position']) {
        expect(hints.textContent).toContain(`winter hub ${command}`);
      }
      const rows = root.querySelectorAll<HTMLElement>('.urgency-row');
      expect(rows.length).toBe(2);
      expect(has(root, `admin-urgencies-swatch-${LONG_NAME}`)).toBe(true);
      expect(rows[0].querySelector('.title')?.textContent).toContain(LONG_NAME);
      expect(rows[1].querySelector('.slug')?.textContent).toContain('unmarked');
      for (const el of [root, hints, ...rows]) {
        expect(el.scrollWidth, `${el.tagName}.${el.className} overflows at ${width}px`).toBeLessThanOrEqual(el.clientWidth);
      }
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
    }, mountUrgenciesList);
  });

  it.each([390, 320])('urgency detail at %ipx: active and retired CLI guidance without write controls or overflow', async (width) => {
    for (const retired of [false, true]) {
      await sweep(width, (root) => {
        for (const action of ['edit', 'replace', 'retire', 'enable']) expect(has(root, `admin-urgency-${action}`)).toBe(false);
        const hints = root.querySelector<HTMLElement>('[data-testid="admin-urgency-cli"]')!;
        expect(hints.textContent).toContain(`winter hub urgency edit ${LONG_NAME} --name <name>`);
        expect(hints.textContent).toContain(`winter hub urgency ${retired ? 'enable' : 'retire'} ${LONG_NAME}`);
        if (!retired) {
          expect(hints.textContent).toContain('--move-to <slug>');
          expect(hints.textContent).toContain('winter hub settings set default_urgency');
          expect(hints.textContent).toContain('winter hub urgency position');
        }
        expectNoOverflow(root, 'admin-urgency-detail', width);
        expectNoOverflow(root, 'admin-urgency-cli', width);
        expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
      }, () => mountUrgencyDetail(retired));
      TestBed.resetTestingModule();
    }
  });
  it.each([1280, 390, 320])('forge picker at %ipx: usable without horizontal overflow', async (width) => {
    await sweep(width, async (root) => {
      const trigger = root.querySelector<HTMLButtonElement>('[data-testid="forge-form-field-forge"]')!;
      expect(trigger).not.toBeNull();
      trigger.click();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const option = document.querySelector<HTMLElement>('[role="option"]')!;
      expect(option?.textContent).toContain('GitHub Enterprise');
      option.click();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(trigger.textContent).toContain('GitHub Enterprise');
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
    }, mountForgeForm);
  });
  it.each([1280, 390, 320])('secret form at %ipx: the value is a masked multi-line control', async (width) => {
    await sweep(width, () => {
      const value = document.querySelector<HTMLTextAreaElement>('[data-testid="secret-form-field-value"]')!;
      const name = document.querySelector<HTMLInputElement>('[data-testid="secret-form-field-name"]')!;
      expect(value?.tagName).toBe('TEXTAREA');
      expect(getComputedStyle(value).getPropertyValue('-webkit-text-security')).toBe('disc');
      expect(value.value).toBe(PEM);
      expect(value.getBoundingClientRect().height).toBeGreaterThan(2 * name.getBoundingClientRect().height);
      expect(value.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      expect(document.querySelector<HTMLButtonElement>('[data-testid="kit-form-save"]')!.disabled).toBe(false);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
    }, mountSecretForm);
  });

  it('desktop: the detail carries its write controls and no CLI command, with no overflow', async () => {
    await sweep(
      1280,
      (root) => {
        expect(has(root, 'sec-replace')).toBe(true);
        expect(has(root, 'sec-retire')).toBe(true);
        expect(has(root, 'sec-cli')).toBe(false);
        expectNoOverflow(root, 'sec-detail', 1280);
      },
      () => mountPanel(true),
    );
  });

  it('desktop: the list offers New', async () => {
    await sweep(
      1280,
      (root) => expect(has(root, 'sec-new')).toBe(true),
      () => mountMaster(true),
    );
  });

  it.each([390, 320])('phone at %ipx: no write control, the CLI command shown, no overflow', async (width) => {
    await sweep(
      width,
      (root) => {
        for (const id of WRITE_IDS) expect(has(root, id), id).toBe(false);
        expect(root.querySelector('[data-testid="sec-cli"]')?.textContent).toContain(CLI.command);
        expectNoOverflow(root, 'sec-detail', width);
        expectNoOverflow(root, 'sec-cli', width);
      },
      () => mountPanel(false),
    );
  });

  it.each([390, 320])('phone at %ipx: revisions stay readable and detail links remain usable', async (width) => {
    await sweep(width, async (root) => {
      await chooseTab(root, 'sec-tab-revisions');
      const rows = root.querySelectorAll<HTMLElement>('.rev-row');
      expect(rows.length).toBe(3);
      rows.forEach((row, index) => {
        const op = row.querySelector<HTMLElement>('.op')!;
        const actor = row.querySelector<HTMLElement>('.who')!;
        expect(op.textContent).toContain(REVISIONS[index].op);
        expect(row.querySelector<HTMLElement>('.rev-body')!.getBoundingClientRect().width).toBeGreaterThan(150);
        expect(actor.getBoundingClientRect().width).toBeGreaterThan(100);
        expect(row.scrollWidth).toBeLessThanOrEqual(row.clientWidth);
      });
      expectNoOverflow(root, 'sec-detail', width);
      expectNoOverflow(root, 'sec-revisions', width);
      await chooseTab(root, 'sec-tab-linked-repository');
      const link = root.querySelector<HTMLAnchorElement>('[data-testid="sec-links"] a')!;
      expect(link.getAttribute('href')).toContain('/setup/repositories/');
      expect(link.getBoundingClientRect().width).toBeGreaterThan(0);
    }, () => mountPanel(false));
  });

  it.each([390, 320])('phone at %ipx: the list has no New and does not overflow', async (width) => {
    await sweep(
      width,
      (root) => {
        expect(has(root, 'sec-new')).toBe(false);
        expect(root.scrollWidth, `list overflows at ${width}px`).toBeLessThanOrEqual(
          document.documentElement.clientWidth,
        );
      },
      () => mountMaster(false),
    );
  });
});
