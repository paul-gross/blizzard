import type { Meta, StoryObj } from '@storybook/angular-vite';

import { CommandHints } from './command-hints';

const TARGET = '--tenant ten_01KZ0000000000000000000000 --hub-url https://hub.example.invalid';

const meta: Meta<CommandHints> = {
  title: 'Core/Command hints',
  component: CommandHints,
  args: {
    testid: 'hints',
    hints: [{ label: 'Inspect it with', command: `winter hub chunk get ch_1 ${TARGET}`, runnable: true, needs: [] }],
  },
  render: (args) => ({ props: args, template: `<fleet-command-hints [hints]="hints" [testid]="testid" />` }),
};
export default meta;

type Story = StoryObj<CommandHints>;

export const Runnable: Story = {};
export const MissingTarget: Story = {
  args: {
    hints: [
      {
        label: 'Inspect it with',
        command: 'winter hub chunk get ch_1 --tenant <tenant-id> --hub-url <hub>',
        runnable: false,
        needs: ['Choose a tenant to fill in <tenant-id>.', 'Set public_url in the hub configuration to fill in <hub>.'],
      },
    ],
  },
};
export const Placeholder: Story = {
  args: {
    hints: [{ label: 'Inspect it with', command: `winter hub chunk get <chunk-id> ${TARGET}`, runnable: false, needs: [] }],
  },
};
export const MultipleCommands: Story = {
  args: {
    hints: [
      { label: 'Inspect the first chunk', command: `winter hub chunk get ch_1 ${TARGET}`, runnable: true, needs: [] },
      { label: 'Inspect the second chunk', command: `winter hub chunk get ch_2 ${TARGET}`, runnable: true, needs: [] },
    ],
  },
};
export const NarrowPhone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const NarrowPhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
