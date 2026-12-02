import { type Session, hasPermission } from './session.domain';

/** Which of the hub's configuration surfaces the caller may reach. */
export interface NavAccess {
  /** The Setup group: open to anyone who reaches either Settings page below. */
  readonly setup: boolean;
  /** Settings → Hub settings: needs `settings:admin`. */
  readonly hubSettings: boolean;
  /** Settings → Members: needs `user:manage` and a configured login — under `auth.mode = "none"` there are no members
   * to manage. */
  readonly members: boolean;
}

/** The one access rule the sidebar and the Settings tab row both gate on. `authEnabled` is whether the hub offers any
 * login provider. */
export function navAccess(session: Session | null | undefined, authEnabled: boolean): NavAccess {
  const members = hasPermission(session, 'user:manage') && authEnabled;
  const hubSettings = hasPermission(session, 'settings:admin');
  return { setup: members || hubSettings, hubSettings, members };
}
