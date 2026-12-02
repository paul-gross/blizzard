import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { RouterLink, RouterLinkActive } from '@angular/router';
import { KitTab, KitTabStrip } from 'fleet/kit';
import { AppLink } from 'fleet/shell';

import { injectNavAccess } from '../core/auth/nav-access';
import { type SettingsSectionKey, visibleSettingsSections } from '../core/sections.model';
import { tabCount } from '../core/tab-count';
import { injectMembersQuery } from './members/members.query';

/**
 * The Settings group's tab row — one tab per {@link visibleSettingsSections} entry the caller may reach under
 * {@link injectNavAccess}, the same rule the sidebar's Settings subs follow, with Members counted. Rendered by the
 * `/settings` shell over each of its views.
 */
@Component({
  selector: 'app-settings-tabs',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitTab, KitTabStrip, RouterLink, RouterLinkActive, AppLink],
  providers: [AppLink],
  templateUrl: './settings-tabs.html',
  styleUrl: './settings-tabs.css',
})
export class SettingsTabs {
  private readonly access = injectNavAccess();
  protected readonly sections = computed(() => visibleSettingsSections(this.access()));
  private readonly membersQuery = injectMembersQuery(() => this.access().members);
  /** The one tab that carries a count. */
  protected readonly membersKey: SettingsSectionKey = 'members';
  protected readonly membersCount = computed(() => tabCount(this.membersQuery.data()));
}
