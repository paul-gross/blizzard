import { CdkMenuTrigger } from '@angular/cdk/menu';
import {
  moduleMetadata,
  type Meta,
  type StoryObj,
} from '@storybook/angular-vite';

import { KitAvatar } from './kit-avatar';
import { KitCloseButton } from './kit-close-button';
import { KitMenu, KitMenuPanel } from './kit-menu';
import { KitMenuItem, KitMenuItemRadio } from './kit-menu-item';

const meta: Meta<KitMenu> = {
  title: 'Kit/Menu',
  component: KitMenu,
  decorators: [
    moduleMetadata({
      imports: [
        KitMenuPanel,
        KitMenuItem,
        KitMenuItemRadio,
        KitAvatar,
        KitCloseButton,
        CdkMenuTrigger,
      ],
    }),
  ],
  args: { ariaLabel: 'Chunk actions', testid: null, size: 'default' },
  argTypes: {
    menu: { table: { disable: true }, control: false },
    size: { control: 'inline-radio', options: ['default', 'icon'] },
  },
  render: (args) => ({
    props: args,
    template: `
      <fleet-kit-menu [menu]="m" [size]="size" [ariaLabel]="ariaLabel" [testid]="testid" />
      <ng-template #m>
        <fleet-kit-menu-panel>
          <fleet-kit-menu-item>Retry chunk</fleet-kit-menu-item>
          <fleet-kit-menu-item>Stop chunk</fleet-kit-menu-item>
          <hr />
          <fleet-kit-menu-item-radio [checked]="true">r-claude</fleet-kit-menu-item-radio>
          <fleet-kit-menu-item-radio>r-chatgpt</fleet-kit-menu-item-radio>
          <hr />
          <fleet-kit-menu-item [cdkMenuTriggerFor]="sub" [submenu]="true">Move to</fleet-kit-menu-item>
        </fleet-kit-menu-panel>
      </ng-template>
      <ng-template #sub>
        <fleet-kit-menu-panel>
          <fleet-kit-menu-item>Top of queue</fleet-kit-menu-item>
          <fleet-kit-menu-item>Bottom of queue</fleet-kit-menu-item>
        </fleet-kit-menu-panel>
      </ng-template>`,
  }),
};
export default meta;

type Story = StoryObj<KitMenu>;

/** Closed: open the panel, and its submenu, by hand. */
export const DefaultTrigger: Story = {};
export const AvatarTrigger: Story = {
  render: (args) => ({
    props: args,
    template: `
      <fleet-kit-menu [menu]="m" [ariaLabel]="ariaLabel" [testid]="testid"><fleet-kit-avatar trigger /></fleet-kit-menu>
      <ng-template #m>
        <fleet-kit-menu-panel>
          <fleet-kit-menu-item>Profile</fleet-kit-menu-item>
          <fleet-kit-menu-item>Sign out</fleet-kit-menu-item>
        </fleet-kit-menu-panel>
      </ng-template>`,
  }),
};
/** Bordered, panel aligned to the trigger's right edge — a trigger at the end of a row of buttons. */
export const BorderedEndAligned: Story = {
  render: (args) => ({
    props: args,
    template: `
      <div style="display: flex; justify-content: flex-end">
        <fleet-kit-menu bordered align="end" [menu]="m" [ariaLabel]="ariaLabel" [testid]="testid" />
      </div>
      <ng-template #m>
        <fleet-kit-menu-panel>
          <fleet-kit-menu-item>Pause</fleet-kit-menu-item>
          <fleet-kit-menu-item>Delete</fleet-kit-menu-item>
        </fleet-kit-menu-panel>
      </ng-template>`,
  }),
};
/** The 30px icon square beside a close button, as a dock header draws the pair. */
export const IconTrigger: Story = {
  render: (args) => ({
    props: args,
    template: `
      <div style="display: flex; justify-content: flex-end; gap: 8px">
        <fleet-kit-menu bordered size="icon" align="end" [menu]="m" [ariaLabel]="ariaLabel" [testid]="testid" />
        <fleet-kit-close-button />
      </div>
      <ng-template #m>
        <fleet-kit-menu-panel>
          <fleet-kit-menu-item>Pause</fleet-kit-menu-item>
          <fleet-kit-menu-item>Delete</fleet-kit-menu-item>
        </fleet-kit-menu-panel>
      </ng-template>`,
  }),
};
