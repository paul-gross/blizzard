import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitGlyph } from './kit-glyph';

const meta: Meta<KitGlyph> = {
  title: 'Kit/Glyph',
  component: KitGlyph,
  args: { glyph: 'pause', label: 'Paused' },
  render: (args) => ({
    props: args,
    template: `<fleet-kit-glyph [glyph]="glyph" [label]="label" />`,
  }),
};
export default meta;

type Story = StoryObj<KitGlyph>;

export const Pause: Story = {};
export const Stop: Story = { args: { glyph: 'stop', label: 'Stopped' } };
export const Info: Story = { args: { glyph: 'info', label: 'info' } };
export const Warning: Story = { args: { glyph: 'warning', label: 'warning' } };
export const Critical: Story = { args: { glyph: 'critical', label: 'critical' } };
export const Unknown: Story = { args: { glyph: 'unknown', label: 'unknown' } };
export const Severities: Story = {
  render: () => ({
    template: `<span style="display: inline-flex; gap: 8px; --kit-glyph-size: 20px; --kit-glyph-stroke: 0.9">
      <fleet-kit-glyph glyph="info" label="info" style="color: var(--cyan)" />
      <fleet-kit-glyph glyph="warning" label="warning" style="color: var(--amber)" />
      <fleet-kit-glyph glyph="critical" label="critical" style="color: var(--red)" />
      <fleet-kit-glyph glyph="unknown" label="unknown" />
    </span>`,
  }),
};
export const Coloured: Story = {
  render: (args) => ({
    props: args,
    template: `<span style="color: var(--amber)"><fleet-kit-glyph [glyph]="glyph" [label]="label" /></span>`,
  }),
};
export const Large: Story = {
  render: (args) => ({
    props: args,
    template: `<span style="--kit-glyph-size: 32px"><fleet-kit-glyph [glyph]="glyph" [label]="label" /></span>`,
  }),
};
