/** A gesture on a host card, emitted once the operator has confirmed it: retire it (forced
 * after the hub refused), revoke its token, enroll it, or dismiss the refusal or enrolled
 * token on screen. */
export type HostVerbEvent =
  | { readonly kind: 'retire'; readonly hostId: string; readonly force: boolean }
  | { readonly kind: 'revoke-token'; readonly hostId: string }
  | { readonly kind: 'enroll'; readonly hostId: string }
  | { readonly kind: 'dismiss' };

/** What the host cards render of the verbs: which of them are offered, which hosts
 * have one in flight, the hub's refusal of an unforced retire, and a token just enrolled —
 * the last two shown only on the card they name. */
export interface HostVerbsVm {
  /** Whether Enroll — a fresh host token — is offered (`runner:add`). */
  readonly canAdd: boolean;
  /** Whether Revoke token and Retire are offered (`runner:retire`). */
  readonly canRetire: boolean;
  readonly pendingHostIds: readonly string[];
  readonly refusal: { readonly hostId: string; readonly message: string } | null;
  readonly enrolled: { readonly hostId: string; readonly token: string } | null;
}

/** The verbs withheld — what a card renders before the container says otherwise. */
export const NO_HOST_VERBS: HostVerbsVm = {
  canAdd: false,
  canRetire: false,
  pendingHostIds: [],
  refusal: null,
  enrolled: null,
};
