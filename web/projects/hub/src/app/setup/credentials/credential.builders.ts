// The credential domain builders specs build their inputs from — domain literals only, no wire, no Angular.
import type { CredentialChoice } from './credential.domain';

/** A live `github.token` credential choice on the GitHub forge. */
export function credentialChoice(overrides: Partial<CredentialChoice> = {}): CredentialChoice {
  return { id: 'cred_1', slug: 'gh-blizzard', binding: 'github.token', forgeId: 'frg_github', retired: false, ...overrides };
}
