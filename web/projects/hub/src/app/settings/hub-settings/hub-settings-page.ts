import { ChangeDetectionStrategy, Component, computed, signal } from '@angular/core';
import { asyncState } from 'fleet/core';
import { injectCommandTarget } from '../../core/auth/command-target';
import { injectMeQuery } from '../../core/auth/me.query';
import { injectNavAccess } from '../../core/auth/nav-access';
import { editBaseOf, groupsOf, hasUnsaved, withDraft, saveOf, withoutError, type SettingDraft } from './hub-settings-draft.model';
import { changesOf, revisionsOf } from './hub-settings.model';
import { injectHubSettingsHistoryQuery, injectHubSettingsQuery } from './hub-settings.query';
import { injectHubSettingsWriter } from './hub-settings.service';
import type { HubSettings } from './hub-settings.domain';
import { HubSettingsView } from './hub-settings-view';

@Component({ selector: 'app-hub-settings-page', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [HubSettingsView], templateUrl: './hub-settings-page.html', styleUrl: './hub-settings-page.css',
  host: { '(window:beforeunload)': 'onBeforeUnload($event)' } })
export class HubSettingsPage {
  protected readonly me = injectMeQuery();
  private readonly commandTarget = injectCommandTarget();
  private readonly access = injectNavAccess();
  protected readonly allowed = computed(() => this.access().hubSettings);
  protected readonly settings = injectHubSettingsQuery(() => this.allowed());
  protected readonly history = injectHubSettingsHistoryQuery(() => this.allowed());
  protected readonly writer = injectHubSettingsWriter();
  protected readonly changes = computed(() => changesOf(this.history.data()?.pages));
  protected readonly revisions = computed(() => revisionsOf(this.changes()));
  protected readonly historyState = computed(() => asyncState(this.history, this.revisions().length === 0));
  protected readonly state = computed(() => asyncState(this.settings, (this.settings.data()?.settings.length ?? 0) === 0));

  /** Drafts for the keys the operator changed. With none, every key follows the live read; while any remains, every key
   * is laid out from the read captured at the first one. */
  private readonly drafts = signal<Readonly<Record<string, SettingDraft>>>({});
  /** The unit each number key was last shown in, kept even when its draft is dropped. */
  private readonly units = signal<Readonly<Record<string, number>>>({});
  /** The settings read the first draft started from; held while any draft remains, so a refetch
   * neither moves the values drafts compare against nor the revision a save is checked at. */
  private readonly captured = signal<HubSettings | null>(null);
  private readonly base = computed(() => editBaseOf(this.captured(), this.settings.data()));
  protected readonly fieldErrors = signal<Readonly<Record<string, string>>>({});
  protected readonly formError = signal<string | null>(null);
  protected readonly groups = computed(() => groupsOf(this.base()?.settings ?? [], this.drafts(), this.units(), this.commandTarget()));
  private readonly dirty = computed(() => hasUnsaved(this.groups()));

  protected onDraft(key: string, draft: SettingDraft): void {
    const next = withDraft({ base: this.base() ?? null, drafts: this.drafts(), units: this.units() }, key, draft);
    this.units.set(next.units);
    this.drafts.set(next.drafts);
    this.captured.set(next.captured);
    if (this.fieldErrors()[key] !== undefined) this.fieldErrors.update((errors) => withoutError(errors, key));
    this.formError.set(null);
  }

  protected onDiscard(): void {
    this.drafts.set({});
    this.units.set({});
    this.captured.set(null);
    this.fieldErrors.set({});
    this.formError.set(null);
  }

  /** Sends every changed key as one write at the revision the page read; the hub applies all of it or none. */
  protected async onSave(): Promise<void> {
    const save = saveOf(this.base()?.revision, this.groups());
    if (save === null || this.writer.pending()) return;
    const outcome = await this.writer.write(save);
    if (outcome.ok) {
      this.onDiscard();
    } else {
      this.fieldErrors.set(outcome.fields);
      this.formError.set(outcome.form);
    }
  }

  protected onBeforeUnload(event: BeforeUnloadEvent): void {
    if (this.dirty()) event.preventDefault();
  }
}
