import { type Member, type MemberRole, canChangeRole, canRevoke, isOwnMember } from './members.domain';
import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  Injector,
  afterNextRender,
  effect,
  inject,
  input,
  output,
  untracked,
} from '@angular/core';

import { FleetWhen, openWord } from 'fleet/core';
import { type KitAsyncStateValue, KitAsyncState, KitBadge, KitButton } from 'fleet/kit';
import { type KitChipOption } from 'fleet/kit/chips';
import { KitSelect } from 'fleet/kit/select';
import { roleChoices } from './members-page.model';

/**
 * The members page's list — presentational: one card per member of the board's tenant, with a role selector and a
 * revoke button gated by the row's `assignableRoles` and `revocable`:
 *
 * - the actor's own row (`currentUserId()`) shows its role as plain text and no revoke button;
 * - a row whose role the actor may not change (no other role offered) shows its role as plain text;
 * - a row the hub marks `revocable` has a revoke button.
 *
 * A member who is also a hub administrator carries a `hub admin` tag beside their username.
 *
 * The body is a list of cards; each card's role select and revoke button are ordinary Tab stops. A role pick disables
 * its card's controls while the change is in flight, and the browser drops focus from the disabled select; once the
 * card is no longer pending, focus returns to that select unless the user has moved it elsewhere meanwhile.
 */
@Component({
  selector: 'app-members-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitBadge, KitButton, KitSelect, FleetWhen],
  templateUrl: './members-list.html',
  styleUrl: './members-list.css',
})
export class MembersList {
  /** The query state governing the list body. */
  readonly state = input.required<KitAsyncStateValue>();

  /** `GET /api/members`'s rows. */
  readonly members = input<readonly Member[]>([]);

  /** The list's accessible name. */
  readonly label = input('Members');

  /** The signed-in actor's own `userId` — their row renders read-only (the hub refuses changing your own). */
  readonly currentUserId = input<string | null>(null);

  /** The user ids a membership change is in flight for; each row's controls disable on its own id. */
  readonly pendingUserIds = input<readonly string[]>([]);

  /** The role each in-flight change gives, by user id; its row's selector shows it until the change settles. */
  readonly pendingRoles = input<ReadonlyMap<string, MemberRole>>(new Map());

  /** Fired with `{userId, role}` when a row's selector picks another role. */
  readonly changeRole = output<{ userId: string; role: MemberRole }>();

  /** Fired with the member whose revoke button was pressed. */
  readonly revoke = output<Member>();

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  /** The card whose role was just picked, until its change settles — focus returns there if it was left adrift. */
  private refocusUserId: string | null = null;

  constructor() {
    effect(() => {
      const pending = this.pendingUserIds();
      untracked(() => {
        const userId = this.refocusUserId;
        if (userId === null || pending.includes(userId)) return;
        this.refocusUserId = null;
        afterNextRender(() => {
          const focused = document.activeElement;
          if (focused && focused !== document.body) return;
          this.roleSelect(userId)?.focus();
        }, { injector: this.injector });
      });
    });
  }

  private roleSelect(userId: string): HTMLElement | null {
    return this.host.nativeElement.querySelector<HTMLElement>(
      `[data-user-id="${CSS.escape(userId)}"] [data-testid="members-list-role-select"]`,
    );
  }

  protected canChangeRole(member: Member): boolean {
    return canChangeRole(member, this.currentUserId());
  }

  protected canRevoke(member: Member): boolean {
    return canRevoke(member, this.currentUserId());
  }

  protected isSelf(member: Member): boolean {
    return isOwnMember(member, this.currentUserId());
  }

  protected isPending(member: Member): boolean {
    return this.pendingUserIds().includes(member.userId);
  }

  protected roleOptions(member: Member): readonly KitChipOption[] {
    const options = roleChoices(member).map((role) => ({ value: role, label: role }));
    return typeof member.role === 'string' ? options : [{ value: member.role.raw, label: member.role.raw }, ...options];
  }

  protected readonly openWord = openWord;

  /** What the row's selector shows; which controls the row renders still follows the member's real role. */
  protected shownRole(member: Member): string {
    return this.pendingRoles().get(member.userId) ?? openWord(member.role);
  }

  protected onRoleChange(member: Member, role: string): void {
    const chosen = roleChoices(member).find((r) => r === role);
    if (chosen === undefined || chosen === member.role) return;
    this.refocusUserId = member.userId;
    this.changeRole.emit({ userId: member.userId, role: chosen });
  }
}
