import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitPanel } from './kit-panel';
import { KitPanelStack } from './kit-panel-stack';

const meta: Meta<KitPanelStack> = {
  title: 'Kit/Panel stack',
  component: KitPanelStack,
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel] },
    template: `
      <fleet-kit-panel-stack>
        <fleet-kit-panel label="Routine">
          <div style="padding: 10px 12px">Prune stale findings · weekly · active</div>
        </fleet-kit-panel>
        <fleet-kit-panel label="Recent runs" [count]="3">
          <div style="padding: 10px 12px">Three runs this week, the last two clean.</div>
        </fleet-kit-panel>
        <fleet-kit-panel label="Measurements">
          <div style="padding: 10px 12px; height: 120px">A taller panel sits at its own natural height.</div>
        </fleet-kit-panel>
      </fleet-kit-panel-stack>`,
  }),
};
export default meta;

type Story = StoryObj<KitPanelStack>;

export const SeveralPanels: Story = {};
export const OnePanel: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel] },
    template: `
      <fleet-kit-panel-stack>
        <fleet-kit-panel label="Routine"><div style="padding: 10px 12px">Prune stale findings</div></fleet-kit-panel>
      </fleet-kit-panel-stack>`,
  }),
};
export const WideContentOnPhone: Story = {
  globals: { viewport: { value: 'phone-sm', isRotated: false } },
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel] },
    template: `
      <fleet-kit-panel-stack>
        <fleet-kit-panel label="Locus">
          <div style="padding: 10px 12px; overflow-wrap: anywhere">
            web/projects/hub/src/app/gardening/routines/routine-panel/routine-panel-recent-runs-and-measurements.css
          </div>
        </fleet-kit-panel>
        <fleet-kit-panel label="Notes"><div style="padding: 10px 12px">The column never widens past the page.</div></fleet-kit-panel>
      </fleet-kit-panel-stack>`,
  }),
};
