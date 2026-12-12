import type { Open } from '../core/open-vocabulary.domain';

/** Why a gate can never hold a chunk; an unknown one is a reason this build cannot name. */
export type KnownUnenforceableGateReason = 'hub-executed' | 'shell-executed' | 'unknown-node';
export type UnenforceableGateReason = Open<KnownUnenforceableGateReason>;

/** A gate a runner declares that no graph lets it enforce, with the reason. */
export interface UnenforceableGate {
  readonly node: string;
  readonly reason: UnenforceableGateReason;
}
