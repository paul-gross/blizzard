/** One choice a {@link NavSwitcher} offers: a project lens (`id` null for All) or a tenant. */
export interface NavOption {
  readonly id: string | null;
  readonly label: string;
  /** The project's palette color; `null` or absent draws the hollow All dot. */
  readonly color?: string | null;
}

/** How a switcher marks its choice: a project's color swatch, or the choice's initial in a box. */
export type NavSwitcherMark = 'swatch' | 'initial';

/** The `data-testid` of the panel row for `option`, under `prefix`; All (`id` null) is `all`. */
export function optionTestid(prefix: string, option: NavOption): string {
  return prefix + (option.id ?? 'all');
}
