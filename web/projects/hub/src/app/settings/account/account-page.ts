import { ChangeDetectionStrategy, Component, computed } from '@angular/core';

import { asyncState } from 'fleet/core';
import { KitAsyncState } from 'fleet/kit';
import { logoutErrorText } from '../../core/auth/logout.model';
import { injectLogoutMutation } from '../../core/auth/logout.mutations';
import { injectMeQuery } from '../../core/auth/me.query';
import { injectTenantSwitch } from '../../core/auth/tenant-switch';
import { AccountView } from './account-view';

/**
 * The `/settings/account` route — a container composing the presentational {@link AccountView}
 * (`bzh:frontend-container-presentational`) from `/api/me`, the caller's memberships with the board's current tenant,
 * and the log out mutation, whose failure the view renders. Loading, a failed read, and no session each render as their own state.
 */
@Component({
  selector: 'app-account-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, AccountView],
  templateUrl: './account-page.html',
  styleUrl: './account-page.css',
})
export class AccountPage {
  private readonly meQuery = injectMeQuery();
  private readonly logoutMutation = injectLogoutMutation();
  protected readonly tenants = injectTenantSwitch();

  protected readonly me = computed(() => this.meQuery.data() ?? null);
  protected readonly state = computed(() => asyncState(this.meQuery, this.me() === null));
  protected readonly currentTenantId = computed(() => this.tenants.current()?.tenant_id ?? null);
  protected readonly logoutPending = computed(() => this.logoutMutation.isPending());
  /** A failed log out's message — the user stays signed in, so the page says why. */
  protected readonly logoutError = computed(() => logoutErrorText(this.logoutMutation.error()));

  protected onLogout(): void {
    this.logoutMutation.mutate();
  }
}
