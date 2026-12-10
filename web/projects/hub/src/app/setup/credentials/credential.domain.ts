import { type Open, readWholeNumber, type Unknown } from 'fleet/core';

import type { ConfigRecordRef } from '../../core/config-history/config-history.domain';

export type CredentialSettingKind = { readonly kind: 'choice'; readonly choices: readonly string[] } | { readonly kind: 'positive-integer' } | Unknown;
export interface CredentialSettingDefinition { readonly key: string; readonly type: CredentialSettingKind }
export interface CredentialBinding { readonly name: string; readonly forgeKind: string; readonly settings: readonly CredentialSettingDefinition[] }
export interface CredentialForgeBindings { readonly forgeId: string; readonly bindings: readonly string[] }
export interface CredentialSettingDraft { readonly binding: string; readonly key: string; readonly type: CredentialSettingKind; readonly text: string }
export interface CredentialDraft { readonly slug: string; readonly name: string; readonly forge: string; readonly binding: string; readonly secret: string; readonly settings: readonly CredentialSettingDraft[] }
export const EMPTY_CREDENTIAL_DRAFT: CredentialDraft = { slug: '', name: '', forge: '', binding: '', secret: '', settings: [] };
export interface Credential {
  readonly id: string; readonly slug: string; readonly name: string; readonly forgeId: string; readonly forgeSlug: string;
  readonly forgeName: string; readonly binding: string; readonly secretName: string; readonly settings: Readonly<Record<string, unknown>>;
  readonly authority: string; readonly retired: boolean; readonly revision: number; readonly createdBy: string;
  readonly createdByName: string | null; readonly createdAt: string;
}
/** The slice of a credential a select offers; it belongs to one forge. */
export type CredentialChoice = Pick<Credential, 'id' | 'slug' | 'binding' | 'forgeId' | 'retired'>;

/** The credentials a form may still pick: the live ones. */
export function liveCredentials<C extends CredentialChoice>(credentials: readonly C[]): readonly C[] {
  return credentials.filter((credential) => !credential.retired);
}

export interface CredentialListItem extends Credential { readonly referrerCount: number }
export interface CredentialDocument extends Credential { readonly referrers: readonly ConfigRecordRef[] }
export interface CredentialCheckScope { readonly repositories?: string[] | null; readonly work_sources?: string[] | null }
export interface CredentialCheckTarget { readonly credentialId: string; readonly scope: CredentialCheckScope }
export type CredentialCheckOutcome = Open<'proven' | 'granted' | 'unproven' | 'refused' | 'unsupported'>;
export type CredentialUseKind = Open<'repository' | 'work_source'>;
export interface CredentialCheckOperation { readonly operation: string; readonly outcome: CredentialCheckOutcome; readonly detail: string | null; readonly diagnostic: { readonly status: number; readonly endpoint: string; readonly message: string } | null }
export interface CredentialCheckUse { readonly id: string; readonly kind: CredentialUseKind; readonly slug: string; readonly reached: boolean; readonly operations: readonly CredentialCheckOperation[] }
export interface CredentialCheck { readonly binding: string; readonly credential: string; readonly grantedPermissions: Readonly<Record<string, string>> | null; readonly mint: CredentialCheckOperation | null; readonly notEvaluated: string; readonly unreachedReason: string | null; readonly uses: readonly CredentialCheckUse[]; readonly variant: string | null; readonly variantContradicted: boolean }
export const POSITIVE_INTEGER_MESSAGE = 'Enter a whole number from 1';
export function readPositiveInteger(text: string): number | null { const n = readWholeNumber(text); return n !== null && n >= 1 ? n : null; }
export function availableBindings(forge: string, eligibility: readonly CredentialForgeBindings[]): readonly string[] { return eligibility.find((item) => item.forgeId === forge)?.bindings ?? []; }
export function withForge(draft: CredentialDraft, forge: string, eligibility: readonly CredentialForgeBindings[]): CredentialDraft { return { ...draft, forge, binding: availableBindings(forge, eligibility).includes(draft.binding) ? draft.binding : '' }; }
export function settingDrafts(bindings: readonly CredentialBinding[]): readonly CredentialSettingDraft[] { return bindings.flatMap((binding) => binding.settings.map((setting) => ({ binding: binding.name, key: setting.key, type: setting.type, text: '' }))); }

/** A presentation row for the proposed credential edit. */
export interface CredentialChange { field: string; old: unknown; new: unknown; old_label: string | null; new_label: string | null }

/** Whether the create draft names a binding the hub no longer offers, so its settings cannot be read. */
export function createSettingsUnavailable(draft: CredentialDraft, bindings: readonly CredentialBinding[]): boolean {
  return !!draft.binding && !bindings.some((binding) => binding.name === draft.binding);
}

/** The keys of settings the draft holds text for that the draft's binding no longer defines. */
export function removedCreateSettings(draft: CredentialDraft, bindings: readonly CredentialBinding[]): readonly string[] {
  const binding = bindings.find((item) => item.name === draft.binding);
  if (!binding) return [];
  return draft.settings.filter((setting) => setting.binding === draft.binding && setting.text.trim() !== '' && !binding.settings.some((item) => item.key === setting.key)).map((setting) => setting.key);
}

/** Re-sync a create draft's settings to the bindings: keep entered text, adopt each setting's current type, add new ones. */
export function withSyncedSettings(draft: CredentialDraft, bindings: readonly CredentialBinding[]): CredentialDraft {
  const definitions = settingDrafts(bindings);
  const settings = draft.settings.map((setting) => {
    const current = definitions.find((item) => item.binding === setting.binding && item.key === setting.key);
    return current ? { ...setting, type: current.type } : setting;
  });
  for (const definition of definitions) {
    if (!settings.some((setting) => setting.binding === definition.binding && setting.key === definition.key)) settings.push(definition);
  }
  return { ...draft, settings };
}
