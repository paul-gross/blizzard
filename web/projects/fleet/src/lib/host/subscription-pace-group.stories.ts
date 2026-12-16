import type { Meta, StoryObj } from '@storybook/angular-vite';

import { SubscriptionPaceGroup } from './subscription-pace-group';
import type { PaceBar, SubscriptionPace } from './subscription-pace.model';

const bar = (window: string, utilizationPct: number, elapsedPct: number): PaceBar => ({ window, utilizationPct, elapsedPct });
const notStarted = (window: string): PaceBar => ({ window, utilizationPct: 0, elapsedPct: 0, notStarted: true });

const SAMPLED: SubscriptionPace = {
  slug: 'claude-max',
  name: 'Claude Max',
  provider: 'anthropic',
  paceBars: [bar('5h', 62, 70), bar('7d', 48, 30)],
  condition: null,
  sampledAt: '2026-07-16T11:55:00.000Z',
  refreshedLabel: 'refreshed 5m ago',
  refreshedTag: '[5m]',
  freshness: 'fresh',
  missReason: null,
  spenders: ['r-claude'],
};

const meta: Meta<SubscriptionPaceGroup> = {
  title: 'Host/Subscription pace group',
  component: SubscriptionPaceGroup,
  args: { subscriptionPaces: [SAMPLED] },
  render: (args) => ({
    props: args,
    template: `<div style="max-width: 480px"><fleet-subscription-pace-group [subscriptionPaces]="subscriptionPaces" /></div>`,
  }),
};
export default meta;

type Story = StoryObj<SubscriptionPaceGroup>;

/** Two running windows, paced. */
export const Sampled: Story = {};
/** A five-hour window whose limit applies but has not started, beside the running weekly window. */
export const NotStarted: Story = { args: { subscriptionPaces: [{ ...SAMPLED, paceBars: [notStarted('5h'), bar('7d', 12, 40)] }] } };
/** Every window not started: still a sample, never "no usage windows reported". */
export const OnlyNotStarted: Story = {
  args: { subscriptionPaces: [{ ...SAMPLED, paceBars: [notStarted('5h'), notStarted('7d')] }] },
};
/** A sample that carried no window at all. */
export const NoUsageWindows: Story = { args: { subscriptionPaces: [{ ...SAMPLED, paceBars: [] }] } };
