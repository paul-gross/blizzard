import { ChangeDetectionStrategy, Component, TemplateRef, computed, input, output } from '@angular/core';
import { RouterLink } from '@angular/router';

import { compactRef, FleetWhen, type Open, openWord } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitBadge,
  KitButton,
  type KitFact,
  KitFactList,
  KitJoinPart,
  KitLink,
  KitProseBlock,
  KitRecordHead,
  KitRef,
  KitSwatch,
  type Tone,
} from 'fleet/kit';
import { FleetFindingFactTimeline } from './finding-fact-timeline';
import type { FindingExit, FindingFact, FindingSeverity, FindingSource, FindingState } from '../core/finding.domain';
import { findingSeverityTone, findingStateTone, isFindingExited } from '../core/finding-state';
import type { FindingTriageVerb } from '../core/finding-triage-verb.domain';
import type { ProposalWorkItemVm } from '../proposals/proposal-panel';
import { AppLink } from 'fleet/shell';
import type { ProjectMarker } from '../core/project-marker';

/** Every single-finding triage verb this panel can dispatch — {@link FindingTriageVerb}
 * minus `supersede`, which names a *second* finding (the absorbing one) that a
 * single-click panel button has nowhere to collect. */
export type FindingPanelTriageVerb = Exclude<FindingTriageVerb, 'supersede'>;

/** The selected finding's own panel view model (`hub finding get`'s own read) —
 * plain data, no query or wire type, `RoutinePanelVm`'s own shape.
 *
 * `introducedRev` is a **git revision**, not a timestamp — it
 * reads e.g. `"4ba7ef06d"` against the live hub, so it renders as plain text here,
 * never through `fleet-when` (the bug this panel's own row sibling,
 * `finding-list.ts`, is dropping from its row rather than carrying forward).
 * `introducedAt` is the authored instant of that same commit, resolved only when
 * the delivery that recorded it named exactly one repository — null otherwise, which
 * the template renders as an explicit "unresolved" state beside the still-shown
 * revision, never as a blank or a dash. `firstObservedAt` is when a routine first
 * recorded the finding at all. */
export interface FindingPanelVm {
  readonly findingId: string;
  readonly findingClass: string;
  readonly locus: string;
  readonly state: Open<FindingState>;
  /** Non-null once the finding has exited. */
  readonly exit: Open<FindingExit> | null;
  readonly observedCount: number;
  readonly introducedRev: string | null;
  readonly introducedAt: string | null;
  readonly firstObservedAt: string | null;
  readonly lastSeenAt: string | null;
  readonly summary: string;
  readonly note: string | null;
  /** The finding's whole append-only fact chain, oldest-first — fed
   * straight to {@link FleetFindingFactTimeline}, which owns its own rendering. */
  readonly facts: readonly FindingFact[];
  readonly workItem: ProposalWorkItemVm | null;
  /** `"routine"` or `"review"`. */
  readonly source: Open<FindingSource>;
  /** Set only when {@link source} is `"review"`. */
  readonly severity: Open<FindingSeverity> | null;
  /** The chunk id whose review raised the
   * finding, set only when {@link source} is `"review"`. */
  readonly raisedByChunkId: string | null;
}

/**
 * The gardening findings tab's single-finding detail panel — the record,
 * its summary and any note as Markdown, the linked work item
 * when one names it, and the single-finding triage verbs. Presentational only.
 * The exit verbs render while the finding has not exited ({@link isFindingExited});
 * `reopen` renders once it has.
 */
@Component({
  selector: 'app-finding-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    KitSwatch,
    KitAsyncState,
    KitBadge,
    KitButton,
    KitFactList,
    KitJoinPart,
    KitProseBlock,
    KitRecordHead,
    FleetFindingFactTimeline,
    FleetWhen,
    RouterLink,
    AppLink,
    KitRef,
    KitLink,
  ],
  templateUrl: './finding-panel.html',
  styleUrl: './finding-panel.css',
})
export class FleetFindingPanel {
  readonly vm = input<FindingPanelVm | null>(null);
  /** The record's project, marked on All with several projects; `null` otherwise. */
  readonly projectMarker = input<ProjectMarker | null>(null);
  readonly state = input.required<KitAsyncStateValue>();

  /** Whether the current identity may triage this finding (`chunk:control`) —
   * `false` withholds every triage button outright. */
  readonly canControl = input(false);

  /** Emitted with the verb a triage button names. */
  readonly triage = output<FindingPanelTriageVerb>();

  protected readonly compactRef = compactRef;
  protected readonly text = openWord;

  /** The record as an aligned fact grid (`fleet-kit-fact-list`, the one owner of
   * this chrome) — a method, not a stored computed, since it depends on both the
   * selected finding and the five `<ng-template>`s the view declares for the rows
   * whose value is markup rather than text, `routine-panel.ts`'s own `recordRows`
   * shape. `severity`/`raised by` append only for a `source ===
   * 'review'` panel. */
  protected factRows(
    panel: FindingPanelVm,
    introduced: TemplateRef<unknown>,
    firstObserved: TemplateRef<unknown>,
    lastSeen: TemplateRef<unknown>,
    severity: TemplateRef<unknown>,
    raisedBy: TemplateRef<unknown>,
  ): readonly KitFact[] {
    const rows: KitFact[] = [
      { label: 'state', value: openWord(panel.state), testid: 'fp-state' },
      { label: 'observed', value: `x${panel.observedCount}`, testid: 'fp-observed' },
      { label: 'introduced', template: introduced, testid: 'fp-introduced' },
      { label: 'first observed', template: firstObserved, testid: 'fp-first-observed' },
      { label: 'last seen', template: lastSeen, testid: 'fp-last-seen' },
    ];
    if (panel.source === 'review') {
      rows.push({ label: 'source', value: 'review', testid: 'fp-source' });
      if (panel.severity) {
        rows.push({ label: 'severity', template: severity, testid: 'fp-severity' });
      }
      if (panel.raisedByChunkId) {
        rows.push({ label: 'raised by', template: raisedBy, testid: 'fp-raised-by' });
      }
    }
    return rows;
  }

  protected readonly exited = computed<boolean>(() => {
    const panel = this.vm();
    return panel !== null && isFindingExited(panel.exit);
  });

  /** The title's state badge tone — `finding-state.ts`'s own mapping, shared with
   * `finding-list.ts`'s row badge so the two never disagree on a state's color.
   * `idle` while nothing is selected; the badge only renders inside the `@if` that
   * already proved the view model is there. */
  protected readonly stateTone = computed<Tone>(() => {
    const panel = this.vm();
    return panel === null ? 'idle' : findingStateTone(panel.state);
  });

  /** The severity fact row's badge tone — `finding-state.ts`'s own mapping, shared
   * with `finding-list.ts`'s row badge so the two never disagree on a severity's
   * color. `idle` while nothing is selected or the panel carries no severity. */
  protected readonly severityTone = computed<Tone>(() => {
    const panel = this.vm();
    return panel?.severity ? findingSeverityTone(panel.severity) : 'idle';
  });
}
