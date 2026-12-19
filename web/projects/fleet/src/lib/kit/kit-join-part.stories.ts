import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitDotJoin, KitJoinPart } from './kit-dot-join';

const meta: Meta<KitJoinPart> = {
  title: 'Kit/Join part',
  component: KitJoinPart,
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitDotJoin] },
    template: `
      <fleet-kit-dot-join>
        <ng-template fleetKitJoinPart>a part</ng-template>
        <ng-template fleetKitJoinPart><a href="#">a linked part</a></ng-template>
        <ng-template fleetKitJoinPart><strong>a marked-up part</strong></ng-template>
      </fleet-kit-dot-join>`,
  }),
};
export default meta;

type Story = StoryObj<KitJoinPart>;

export const Parts: Story = {};
