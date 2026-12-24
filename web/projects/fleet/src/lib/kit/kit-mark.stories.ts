import type { Meta, StoryObj } from '@storybook/angular-vite';
import { fn } from 'storybook/test';

import { KitMark } from './kit-mark';

const ICON = 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"%3E%3Ccircle cx="10" cy="10" r="8" fill="%23888888"/%3E%3C/svg%3E';

const meta: Meta<KitMark> = {
  title: 'Kit/Mark',
  component: KitMark,
  args: { imageLoaded: fn() },
};
export default meta;
type Story = StoryObj<KitMark>;
export const Emoji: Story = { args: { emoji: '🔥' } };
export const Image: Story = { args: { iconUrl: ICON } };
export const Neither: Story = {};
export const EmojiAndImage: Story = { args: { emoji: '🔥', iconUrl: ICON } };
export const Larger: Story = {
  args: { emoji: '🔥' },
  render: (args) => ({ props: args, template: `<fleet-kit-mark style="--kit-mark-size: 24px; font-size: 24px" [emoji]="emoji" />` }),
};
