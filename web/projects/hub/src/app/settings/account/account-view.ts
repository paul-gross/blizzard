import { ChangeDetectionStrategy, Component, TemplateRef, computed, input, output, viewChild } from '@angular/core';

import { compactRef } from 'fleet/core';
import { type KitFact, KitBadge, KitButton, KitErrorLine, KitFactList, KitPanel, KitSectionHead } from 'fleet/kit';
import type { Membership, Session } from '../../core/auth/session.domain';

/**
 * The signed-in person's own settings — presentational: their profile, their tenant memberships with the current one
 * marked and the permissions held in it, where appearance lives, and a log out. Ids show shortened through
 * `compactRef`; the full id is each one's tooltip.
 */
@Component({
  selector: 'app-account-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitPanel, KitBadge, KitButton, KitErrorLine, KitFactList, KitSectionHead],
  templateUrl: './account-view.html',
  styleUrl: './account-view.css',
})
export class AccountView {
  /** The signed-in person, from `/api/me`. */
  readonly me = input.required<Session>();
  /** Every tenant the person is a member of. */
  readonly memberships = input<readonly Membership[]>([]);
  /** The tenant the board acts in, or `null` before it is settled. */
  readonly currentTenantId = input<string | null>(null);
  /** Whether a log out is in flight; the button disables while it is. */
  readonly logoutPending = input(false);
  /** Why the last log out failed, or `null`. */
  readonly logoutError = input<string | null>(null);

  /** Fired when Log out is pressed. */
  readonly logout = output<void>();

  private readonly userIdTemplate = viewChild.required<TemplateRef<unknown>>('userId');

  protected readonly profile = computed<readonly KitFact[]>(() => [
    { label: 'Display name', value: this.me().display_name },
    { label: 'Username', value: this.me().username },
    { label: 'User id', template: this.userIdTemplate(), testid: 'account-user-id' },
  ]);

  protected readonly compactRef = compactRef;
}
