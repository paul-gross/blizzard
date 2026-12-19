import type { Meta, StoryObj } from '@storybook/angular-vite';

import { KitBadge } from './kit-badge';
import { KitButton } from './kit-button';
import { KitJoinPart } from './kit-dot-join';
import { KitRecordHead } from './kit-record-head';
import { KitSwatch } from './kit-swatch';

const imports = [KitBadge, KitButton, KitJoinPart, KitSwatch];
const lead = `<fleet-kit-swatch fleetKitRecordLead color="#336699" label="Platform engineering" />`;
const parts = `
  <ng-template fleetKitJoinPart>nightly-sweep</ng-template>
  <ng-template fleetKitJoinPart><fleet-kit-badge tone="spawning">enabled</fleet-kit-badge></ng-template>`;
const actions = `
  <ng-container fleetKitRecordActions>
    <fleet-kit-button variant="primary">Run…</fleet-kit-button>
    <fleet-kit-button>Edit</fleet-kit-button>
    <fleet-kit-button variant="danger">Retire</fleet-kit-button>
  </ng-container>`;
const head = (content: string, style = '') =>
  `<fleet-kit-record-head style="${style}" [name]="name" [level]="level" [nameRole]="nameRole">${content}</fleet-kit-record-head>`;

const meta: Meta<KitRecordHead> = {
  title: 'Kit/Record head',
  component: KitRecordHead,
  args: { name: 'Nightly sweep', level: 3, nameRole: 'name' },
  argTypes: {
    level: { control: 'select', options: [2, 3] },
    nameRole: { control: 'select', options: ['name', 'ref'] },
  },
  render: (args) => ({ props: args, moduleMetadata: { imports }, template: head(lead + parts + actions) }),
};
export default meta;

type Story = StoryObj<KitRecordHead>;

/** The head with this content in place of the full set. */
const showing = (content: string, style?: string): Story['render'] => (args) => ({
  props: args,
  moduleMetadata: { imports },
  template: head(content, style),
});

export const Full: Story = {};
export const NameOnly: Story = { render: showing('') };
export const WithoutLead: Story = { render: showing(parts + actions) };
export const WithoutParts: Story = { render: showing(lead + actions) };
export const WithoutActions: Story = { render: showing(lead + parts) };
export const RefName: Story = { args: { name: 'C-3YJ9', nameRole: 'ref' } };
export const HeadingLevel2: Story = { args: { level: 2 } };
/** The narrowest head that keeps its actions beside the name. */
export const At560: Story = { render: showing(lead + parts + actions, 'width: 560px') };
/** One pixel narrower: the actions take their own row. */
export const At559: Story = { render: showing(lead + parts + actions, 'width: 559px') };
/** A name and a part that wrap, beside more actions than one row holds. */
export const Overflowing: Story = {
  args: { name: 'Docstrings that narrate a parameter the function no longer takes' },
  render: showing(
    `${lead}
    <ng-template fleetKitJoinPart>web/projects/hub/src/app/garden/routines/routine-panel-recent-runs.css:42</ng-template>
    <ng-container fleetKitRecordActions>
      <fleet-kit-button>Resolve</fleet-kit-button>
      <fleet-kit-button>Confirm gone</fleet-kit-button>
      <fleet-kit-button>Won't fix</fleet-kit-button>
      <fleet-kit-button>Not a finding</fleet-kit-button>
    </ng-container>`,
  ),
};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { ...Overflowing, globals: { viewport: { value: 'phone-sm', isRotated: false } } };
