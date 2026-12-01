import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';
import { KitButton, KitErrorLine, KitSkeleton } from 'fleet/kit';
import { KitDialog } from 'fleet/kit/dialog';

import { CredentialCheckTable } from './credential-check-table';

import { checkFailure, checkHeading, type CredentialCheckTarget, isCheckFor, shownCheckVm } from './credentials.model';
import { injectCheckCredentialMutation } from './credentials.mutations';

/**
 * The Check action on a record acting with a credential — the header button posting the read-only check of its
 * target, disabled while it runs, and the dialog it opens showing the check pending, then its failure or answer
 * (only while they are for the current target). Renders nothing without a target.
 */
@Component({
  selector: 'app-credential-check',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CredentialCheckTable, KitButton, KitDialog, KitErrorLine, KitSkeleton],
  templateUrl: './credential-check.html',
  styleUrl: './credential-check.css',
})
export class CredentialCheck {
  /** The credential to check and the uses to check it against. */
  readonly target = input<CredentialCheckTarget | null>(null);
  /** The checked record's name, for the dialog's title; empty for none. */
  readonly name = input('');
  /** Why the check is unavailable — shown as a disabled button with this title; `null` for an ordinary check. */
  readonly locked = input<string | null>(null);

  protected readonly open = signal(false);
  protected readonly heading = computed(() => checkHeading(this.name()));

  protected readonly mutation = injectCheckCredentialMutation();
  private readonly current = computed(() => {
    const target = this.target();
    return target !== null && isCheckFor(this.mutation.variables(), target);
  });
  protected readonly vm = computed(() => shownCheckVm(this.mutation.data(), this.current()));
  protected readonly error = computed(() => checkFailure(this.mutation.isError(), this.mutation.error(), this.current()));

  protected run(): void {
    const target = this.target();
    if (!target) return;
    this.open.set(true);
    this.mutation.mutate(target);
  }

  protected close(): void {
    this.open.set(false);
  }
}
