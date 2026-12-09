import type { Member, MemberRole } from './members.domain';
import { ChangeDetectionStrategy, Component, computed, signal } from '@angular/core';

import { asyncState, injectPendingMutationVariables } from 'fleet/core';
import { KitErrorLine } from 'fleet/kit';
import { KitConfirmDialog } from 'fleet/kit/dialog';
import { injectMeQuery } from '../../core/auth/me.query';
import { memberRoleMutationKey, revokeMemberMutationKey } from '../../core/mutation-keys';
import { MembersList } from './members-list';
import { injectMembersQuery } from './members.query';
import {
  type MemberRoleVars,
  type RevokeMemberVars,
  injectMemberRoleMutation,
  injectRevokeMemberMutation,
} from './members.mutations';
import { memberChangeErrorText, memberRows, pendingMemberIds, revokePrompt } from './members-page.model';

/**
 * The `/settings/members` route — the members of the tenant the board acts in. A container composing the presentational
 * {@link MembersList} (`bzh:frontend-container-presentational`) from `GET /api/members` and `/api/me` (the actor's own
 * id, so their row stays read-only).
 *
 * A change the hub refuses is this page's own error line (`members-page.spec.ts`). A revocation asks first.
 */
@Component({
  selector: 'app-members-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [MembersList, KitConfirmDialog, KitErrorLine],
  templateUrl: './members-page.html',
  styleUrl: './members-page.css',
})
export class MembersPage {
  protected readonly membersQuery = injectMembersQuery();
  private readonly meQuery = injectMeQuery();
  private readonly roleMutation = injectMemberRoleMutation();
  private readonly revokeMutation = injectRevokeMemberMutation();

  private readonly pendingRoles = injectPendingMutationVariables<MemberRoleVars>(memberRoleMutationKey);
  private readonly pendingRevokes = injectPendingMutationVariables<RevokeMemberVars>(revokeMemberMutationKey);

  /** The user ids a membership change is in flight for — each row's controls disable on their own id. */
  protected readonly pendingUserIds = computed(() => pendingMemberIds(this.pendingRoles(), this.pendingRevokes()));

  /** The list's rows: each shows the role an in-flight change gives until it settles. */
  protected readonly rows = computed(() => memberRows(this.membersQuery.data() ?? [], this.pendingRoles()));

  protected readonly currentUserId = computed(() => this.meQuery.data()?.user_id ?? null);

  /** The listing state, including a settled empty result. */
  protected readonly triadState = computed(() => asyncState(this.membersQuery, this.membersQuery.data()?.length === 0));

  /** The last refused change's own `detail`, or `null`. Starting either change clears the other's error, so the line
   * always speaks of the latest attempt. */
  protected readonly changeError = computed<string | null>(() =>
    memberChangeErrorText(this.roleMutation.error() ?? this.revokeMutation.error()),
  );

  /** The member a revocation is waiting on confirmation for. */
  protected readonly revoking = signal<Member | null>(null);

  protected readonly revokeConfirm = computed(() => revokePrompt(this.revoking()));

  protected onChangeRole(vars: { userId: string; role: MemberRole }): void {
    this.revokeMutation.reset();
    this.roleMutation.mutate(vars);
  }

  protected onRevoke(member: Member): void {
    this.revoking.set(member);
  }

  protected onRevokeConfirmed(): void {
    const member = this.revoking();
    this.revoking.set(null);
    if (member === null) return;
    this.roleMutation.reset();
    this.revokeMutation.mutate({ userId: member.userId });
  }

  protected onRevokeCancelled(): void {
    this.revoking.set(null);
  }
}
