import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitLink } from './kit-link';

const meta: Meta<KitLink & { label: string }> = {
  title: 'Kit/Link',
  component: KitLink,
  args: { label: 'Nightly dependency sweep' },
  render: (args) => ({
    props: args,
    template: `<a fleetKitLink href="#link">{{ label }}</a>`,
  }),
};
export default meta;

type Story = StoryObj<KitLink & { label: string }>;

/** A link at rest. Hover it for the underline; tab to it for the underline and the focus ring. */
export const Default: Story = {};
/** A long name, wrapping where its own caller lets it. */
export const LongLabel: Story = {
  args: { label: 'Sweep every service for dependencies whose upstream has published a security advisory' },
  render: (args) => ({
    props: args,
    template: `<div style="width: 220px"><a fleetKitLink href="#link">{{ label }}</a></div>`,
  }),
};
