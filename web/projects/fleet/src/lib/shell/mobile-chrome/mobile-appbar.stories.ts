import { moduleMetadata, type Meta, type StoryObj } from '@storybook/angular-vite';

import { KitSkeleton } from '../../kit/kit-skeleton';
import { MobileAppbar } from './mobile-appbar';

type Args = MobileAppbar & { title: string };

const meta: Meta<Args> = {
  title: 'Shell/Mobile appbar',
  component: MobileAppbar,
  decorators: [moduleMetadata({ imports: [KitSkeleton] })],
  args: { productRole: 'hub', testid: 'mobile-appbar', label: null, title: 'grosscode' },
  globals: { viewport: { value: 'phone', isRotated: false } },
  render: (args) => ({
    props: args,
    template: `
      <fleet-mobile-appbar [productRole]="productRole" [testid]="testid" [label]="label">
        <span fleetMobileTitle style="min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--label); font-size: var(--fs-sm)">{{ title }}</span>
        <span fleetMobileStatus style="color: var(--label); font-size: var(--fs-sm)">$1.23</span>
      </fleet-mobile-appbar>`,
  }),
};
export default meta;

type Story = StoryObj<Args>;

export const Default: Story = {};
export const Runner: Story = { args: { productRole: 'runner' } };
export const DefaultSmall: Story = {
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
};
/** A title too long for the room, which truncates in its slot. */
export const LongTitle: Story = {
  args: { title: 'a tenant with a very long display name that cannot fit' },
};
export const LongTitleSmall: Story = {
  args: { title: 'a tenant with a very long display name that cannot fit' },
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
};
/** The boot shell's frame: skeleton placeholders where the tenant and the account will be. */
export const Loading: Story = {
  args: { label: 'Winter Fleet hub loading' },
  render: (args) => ({
    props: args,
    template: `
      <fleet-mobile-appbar [productRole]="productRole" [testid]="testid" [label]="label">
        <fleet-kit-skeleton fleetMobileTitle [rows]="1" style="flex: none; width: 64px; --kit-skeleton-height: 9px" />
        <fleet-kit-skeleton fleetMobileTrailing [rows]="1" style="flex: none; width: 24px; --kit-skeleton-height: 24px; --kit-skeleton-radius: 50%" />
      </fleet-mobile-appbar>`,
  }),
};
export const LoadingSmall: Story = {
  ...Loading,
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
};
