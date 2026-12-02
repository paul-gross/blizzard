import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { KitBadge } from 'fleet/kit';

import { checkUseGroups, checkVerdict, type CredentialCheckVm } from './credentials.model';

/**
 * A credential check's answer — presentational, sized for a small dialog: a verdict line, the binding and variant,
 * the mint when the credential mints its token, a warning when the declared variant contradicts the token, one stacked
 * block per repository or work source with something to say (a use the check did not wholly answer marked
 * unreached), the uses that passed and those never reached each folded into one expandable line, and what the
 * check does not evaluate.
 */
@Component({
  selector: 'app-credential-check-table',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, NgTemplateOutlet],
  templateUrl: './credential-check-table.html',
  styleUrl: './credential-check-table.css',
})
export class CredentialCheckTable {
  readonly vm = input.required<CredentialCheckVm>();
  protected readonly verdict = computed(() => checkVerdict(this.vm()));
  protected readonly groups = computed(() => checkUseGroups(this.vm()));
}
