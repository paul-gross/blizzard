import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitDividedItem, KitDividedList } from './kit-divided-list';
import { KitPanel } from './kit-panel';

const meta: Meta<KitDividedList> = {
  title: 'Kit/Divided list',
  component: KitDividedList,
  args: { label: 'Recent runs', ordered: false },
  render: (args) => ({
    props: { ...args, runs: ['run-0412 · clean', 'run-0411 · 2 findings', 'run-0410 · clean'] },
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Recent runs">
        <fleet-kit-divided-list [label]="label" [ordered]="ordered">
          @for (run of runs; track run) {
            <ng-template fleetKitDividedItem>{{ run }}</ng-template>
          }
        </fleet-kit-divided-list>
      </fleet-kit-panel>`,
  }),
};
export default meta;

type Story = StoryObj<KitDividedList>;

export const Many: Story = {};
export const Ordered: Story = { args: { ordered: true } };
export const CompactDashed: Story = {
  render: (args) => ({
    props: { ...args, runs: ['run-0412 · clean', 'run-0411 · 2 findings', 'run-0410 · clean'] },
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Recent runs">
        <fleet-kit-divided-list [label]="label" [ordered]="ordered"
          style="--kit-divided-list-inset-block: 4px; --kit-divided-list-divider-style: dashed">
          @for (run of runs; track run) {
            <ng-template fleetKitDividedItem>{{ run }}</ng-template>
          }
        </fleet-kit-divided-list>
      </fleet-kit-panel>`,
  }),
};
export const One: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Recent runs">
        <fleet-kit-divided-list [label]="label"><ng-template fleetKitDividedItem>run-0412 · clean</ng-template></fleet-kit-divided-list>
      </fleet-kit-panel>`,
  }),
};
export const Unlabelled: Story = { args: { label: null } };
export const Empty: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Recent runs">
        <fleet-kit-divided-list [label]="label" />
        <div style="padding: 10px 12px">The list renders nothing; this line is the panel's own.</div>
      </fleet-kit-panel>`,
  }),
};
export const LongItems: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Findings" style="max-width: 320px">
        <fleet-kit-divided-list [label]="label">
          <ng-template fleetKitDividedItem>
            <span style="overflow-wrap: anywhere">web/projects/hub/src/app/gardening/routines/routine-panel/routine-panel.css</span>
          </ng-template>
          <ng-template fleetKitDividedItem>
            A long sentence that wraps onto several lines inside its item, with the hairline still between items only.
          </ng-template>
        </fleet-kit-divided-list>
      </fleet-kit-panel>`,
  }),
};
export const InsideInsetBody: Story = {
  render: (args) => ({
    props: args,
    moduleMetadata: { imports: [KitPanel, KitDividedItem] },
    template: `
      <fleet-kit-panel label="Chores">
        <div style="padding: 10px 12px">
          <fleet-kit-divided-list [label]="label" style="--kit-divided-list-inset-inline: 0">
            <ng-template fleetKitDividedItem>prune-findings</ng-template>
            <ng-template fleetKitDividedItem>refresh-graphs</ng-template>
          </fleet-kit-divided-list>
        </div>
      </fleet-kit-panel>`,
  }),
};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
