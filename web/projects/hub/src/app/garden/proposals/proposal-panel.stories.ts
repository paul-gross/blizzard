import { provideRouter, withDisabledInitialNavigation } from '@angular/router';
import { applicationConfig, type Meta, type StoryObj } from '@storybook/angular-vite';
import { FleetProposalPanel } from './proposal-panel';

const meta: Meta<FleetProposalPanel> = {
  title: 'Hub garden/Proposal panel', component: FleetProposalPanel,
  decorators: [applicationConfig({ providers: [provideRouter([], withDisabledInitialNavigation())] })],
  args: { state: 'ready', evidenceState: 'ready', canControl: true,
    vm: { proposalId: 'gprop_12345678', origin: { kind: 'routine-run', routineName: 'comments' }, proposalClass: 'fix-the-source', title: 'Improve the docs', body: 'Several modules need clearer guidance.', closure: null, createdAt: '2026-01-01T00:00:00Z', hasFindings: true },
    evidence: [
      { findingId: 'fin_1', locus: 'src/a.py:1', summary: 'Stale docstring', state: 'live', exit: null, workItem: null, pending: false },
      { findingId: 'fin_2', locus: 'src/winter_fleet/exceptionally-long-unbroken-operator-facing-subsystem-identifier-without-breaks/proposal_evidence_module.py:982', summary: 'Missing context', state: 'live', exit: null, workItem: null, pending: false },
    ],
  },
};
export default meta;
type Story = StoryObj<FleetProposalPanel>;
export const Evidence: Story = {};
export const Phone: Story = { globals: { viewport: { value: 'phone', isRotated: false } } };
export const PhoneSmall: Story = { globals: { viewport: { value: 'phone-sm', isRotated: false } } };
