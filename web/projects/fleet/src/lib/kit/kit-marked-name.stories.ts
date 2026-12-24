import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitMarkedName } from './kit-marked-name';

const ICON =
  'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"%3E%3Ccircle cx="10" cy="10" r="8" fill="%2345c4a0"/%3E%3C/svg%3E';

const meta: Meta<KitMarkedName> = {
  title: 'Kit/Marked name',
  component: KitMarkedName,
  args: { name: 'r-claude', mark: { emoji: '🤖', iconUrl: null }, beside: false },
};
export default meta;
type Story = StoryObj<KitMarkedName>;

/** The mark stands in for the name, which is its tooltip. */
export const Emoji: Story = {};
export const Image: Story = { args: { mark: { emoji: null, iconUrl: ICON } } };
export const NoMark: Story = { args: { mark: null } };
/** An image not read yet, or one the browser cannot draw, leaves the name. */
export const ImagePending: Story = { args: { mark: { emoji: null, iconUrl: null } } };
export const ImageFailed: Story = { args: { mark: { emoji: null, iconUrl: 'data:image/png;base64,AA==' } } };
export const EmojiBeside: Story = { args: { beside: true } };
export const ImageBeside: Story = { args: { beside: true, mark: { emoji: null, iconUrl: ICON } } };
/** The name clips as its container's text; the mark beside it stays. */
export const LongNameBeside: Story = {
  args: { beside: true, name: 'a-runner-whose-name-outgrows-its-column' },
  render: (args) => ({
    props: args,
    template: `<div style="width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap"><fleet-kit-marked-name [name]="name" [mark]="mark" [beside]="beside" /></div>`,
  }),
};
