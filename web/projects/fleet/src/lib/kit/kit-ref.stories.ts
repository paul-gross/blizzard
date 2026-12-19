import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitRef } from './kit-ref';

const meta: Meta<KitRef & { ref: string }> = {
  title: 'Kit/Ref',
  component: KitRef,
  args: { ref: 'C-3YJ9' },
  render: (args) => ({
    props: args,
    template: `<a fleetKitRef href="#ref">{{ ref }}</a>`,
  }),
};
export default meta;

type Story = StoryObj<KitRef & { ref: string }>;

/** A ref that links nowhere: the ref colour alone, hovered or not, and no tab stop. */
export const Span: Story = {
  render: (args) => ({
    props: args,
    template: `<span fleetKitRef>{{ ref }}</span>`,
  }),
};
/** A linked ref at rest. Hover it for the underline; tab to it for the underline and the focus ring. */
export const Anchor: Story = {};
/** A full commit hash, wrapping where its own caller lets it. */
export const LongRef: Story = {
  args: { ref: '9f2c4e1a7b3d5860fedcba9876543210fedcba98' },
  render: (args) => ({
    props: args,
    template: `<div style="width: 160px; overflow-wrap: anywhere"><a fleetKitRef href="#ref">{{ ref }}</a></div>`,
  }),
};
/** A run of linked refs, to tab through. */
export const InARow: Story = {
  render: () => ({
    template: `
      <p><a fleetKitRef href="#a">C-3YJ9</a> · <a fleetKitRef href="#b">F-1RJ1</a> · <a fleetKitRef href="#c">9f2c4e1</a> · <span fleetKitRef>feat/kit-ref-link</span></p>`,
  }),
};
