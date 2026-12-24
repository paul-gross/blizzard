import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitPanel } from './kit-panel';

const meta: Meta<KitPanel> = {
  title: 'Kit/Panel',
  component: KitPanel,
  args: { label: 'Runners', mark: null, count: 3, countTestid: null, accent: null, bodyScroll: true, inset: true },
  render: (args) => ({
    props: args,
    template: `
      <fleet-kit-panel [label]="label" [count]="count" [countTestid]="countTestid" [accent]="accent" [bodyScroll]="bodyScroll" [inset]="inset">
        <ul style="margin: 0; padding: 0; list-style: none">
          <li>r-claude — Claude Code, 2 of 4 slots busy</li>
          <li>r-chatgpt — OpenCode, 1 of 4 slots busy</li>
          <li>xps — host, heartbeat steady</li>
        </ul>
      </fleet-kit-panel>`,
  }),
};
export default meta;

type Story = StoryObj<KitPanel>;

export const Labelled: Story = {};
export const WithoutCount: Story = { args: { count: null } };
export const Accented: Story = { args: { accent: 'var(--red)' } };
export const Marked: Story = {
  args: { mark: { emoji: '📦', iconUrl: null }, label: 'adv-dwf', count: null },
  render: (args) => ({ props: args, template: `<fleet-kit-panel [label]="label" [mark]="mark">One minted graph.</fleet-kit-panel>` }),
};
export const Unlabelled: Story = { args: { label: null, count: null } };
/** An edge-to-edge body: the rows run the panel's width and pad themselves. */
export const EdgeToEdge: Story = {
  args: { inset: false },
  render: (args) => ({
    props: args,
    template: `
      <fleet-kit-panel [label]="label" [count]="count" [countTestid]="countTestid" [accent]="accent" [bodyScroll]="bodyScroll" [inset]="inset">
        <ul style="margin: 0; padding: 0; list-style: none">
          <li style="padding: 6px var(--panel-inset-inline); border-bottom: 1px solid var(--line)">r-claude — Claude Code, 2 of 4 slots busy</li>
          <li style="padding: 6px var(--panel-inset-inline); border-bottom: 1px solid var(--line)">r-chatgpt — OpenCode, 1 of 4 slots busy</li>
        </ul>
      </fleet-kit-panel>`,
  }),
};
