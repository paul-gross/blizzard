import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitDividedItem, KitDividedList } from './kit-divided-list';

const meta: Meta<KitDividedItem> = {
  title: 'Kit/Divided item',
  component: KitDividedItem,
  args: { label: null },
  render: (args) => ({
    props: { ...args, showThird: true },
    moduleMetadata: { imports: [KitDividedList] },
    template: `
      <fleet-kit-divided-list label="Hosts">
        <ng-template fleetKitDividedItem [label]="label">amd-9950x</ng-template>
        <ng-template fleetKitDividedItem>xps</ng-template>
        @if (showThird) {
          <ng-template fleetKitDividedItem>a conditional item, in template order</ng-template>
        }
      </fleet-kit-divided-list>`,
  }),
};
export default meta;

type Story = StoryObj<KitDividedItem>;

export const Items: Story = {};
export const Named: Story = { args: { label: 'Runner amd-9950x' } };
