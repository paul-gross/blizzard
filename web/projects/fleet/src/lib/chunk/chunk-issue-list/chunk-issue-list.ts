import { ChangeDetectionStrategy, Component, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import type { WorkItemAuthor as WorkItemAuthorView, WorkItem as WorkItemEntry } from '../chunk-detail/work-item.model';
import { KitAccordionGroup } from '../../kit/kit-accordion-group';
import { KitAccordionSection } from '../../kit/kit-accordion-section';
import { KitAsyncState } from '../../kit/kit-async-state';
import { KitBadge } from '../../kit/kit-badge';
import { KitMarkdown } from '../../kit/kit-markdown';
import { KitSectionHead } from '../../kit/kit-section-head';
import type { Tone } from '../../kit/tone';
import { KitRef } from '../../kit/kit-ref';
import { KitLink } from '../../kit/kit-link';
import { MarkedNames } from '../../core/marks/marked-names';
import type { NamePart } from '../../core/marks/name-part';
import { injectRunnerHostNames, runnerDisplayParts } from '../../core/runner-display-name';
import { AppLink } from '../../core/app-scope';
import { openLookup } from '../../core/open-lookup';
import { openWord } from '../../core/open-vocabulary.domain';

/** A stated priority's badge tone — advice for the triaging human, never
 * a queue position, so it borrows the shared urgency ladder rather than inventing one. A
 * priority this build does not know reads `idle`. */
const PRIORITY_TONE = openLookup<'low' | 'normal' | 'high', Tone>({ high: 'needs', normal: 'waiting', low: 'idle' }, () => 'idle');

/**
 * A chunk's resolved work items as a one-line-per-issue accordion — the
 * ticket name first (the thing worth reading, carrying the visual weight)
 * then the work ref to its right as `- source#ref`, an independently
 * clickable address. Each row's own header is the accordion trigger, and the list is one
 * {@link KitAccordionGroup} (Up/Down between headers);
 * expanding it reveals the item's own idiom — a forge
 * pointer's title/body/messages, or a hub pointer's markdown body,
 * authorship line, and stated priority, discriminated by
 * {@link WorkItemEntry.hub_source hub_source} — the wire's own classification,
 * carried on every entry regardless of fetch outcome.
 *
 * Daemon-agnostic ({@link ChunkTimeline}/{@link ChunkArtifactsPanel}'s own
 * shape): inputs off the shared work-item domain type alone, no
 * injection, so both the hub and the runner mount it verbatim. Presentational
 * only — {@link items} is already the resolved, successful read; the
 * loading/error/empty triad around that read stays the caller's own
 * (`ChunkIssuePane`'s `fleet-kit-async-state` wrapper), so this component
 * never sees an empty array in practice and holds no empty-state rendering
 * of its own.
 *
 * Default expansion (`bzh` per-instance rule, not a config the caller passes
 * in — it is purely a function of how many issues there are): a lone issue
 * starts expanded, since there is nothing else on the row to scan past; two
 * or more start collapsed, so a grouped chunk's issue list reads as a list of
 * headers first. That default is *only* a default — {@link KitAccordionSection}'s
 * `expanded` is the consumer's to own, so the operator toggling one section leaves the rest
 * exactly as they were, and more than one section can read open at once.
 */
@Component({
  selector: 'fleet-chunk-issue-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAccordionGroup, KitAccordionSection, KitAsyncState, KitBadge, KitMarkdown, KitSectionHead, RouterLink, AppLink, KitRef, KitLink, MarkedNames],
  templateUrl: './chunk-issue-list.html',
  styleUrl: './chunk-issue-list.css',
})
export class ChunkIssueList {
  private readonly runnerHosts = injectRunnerHostNames();

  /** The chunk's resolved work items — already past the loading/error/empty
   * triad, one entry per pointer. */
  readonly items = input.required<readonly WorkItemEntry[]>();

  /** The chunk detail route's own path segments, before a chunk id —
   * lets a consumer outside the desktop board point a fleet author's chunk link
   * elsewhere without `fleet` hardcoding a hub route (`ChunkDetailHeader`'s own
   * `linkBase` follows the same convention). */
  readonly linkBase = input<readonly string[]>(['/board', 'chunk']);

  /** Which sections the operator has explicitly toggled, keyed by
   * {@link keyFor} — absent from this map, a section reads whatever
   * {@link defaultExpanded} says. A plain signal rather than one input/output
   * pair per section: nothing outside this list needs to know or drive which
   * issue is open, so the state stays local UI state, not a query result. */
  private readonly expandedOverrides = signal<ReadonlyMap<string, boolean>>(new Map());

  /** The stable per-item key {@link KitAccordionSection.sectionId} and the
   * override map both key on — the same `source:ref` pair the pre-accordion
   * card's own `@for` tracked by. */
  protected keyFor(item: WorkItemEntry): string {
    return `${item.source}:${item.ref}`;
  }

  /** The ref half of the row, `slug#ref` — {@link WorkItemEntry.label} when
   * the pointer's source resolved one, else the pair assembled under the source's slug. */
  protected refText(item: WorkItemEntry): string {
    return item.label ?? `${item.slug ?? item.source}#${item.ref}`;
  }

  /** The name half of the row. `'—'` — the app's own placeholder for a
   * missing legible name (`chunk-facts.html`'s node-name fallback) — stands
   * in for a null/blank title, the toy-api-style live case where the forge
   * read itself failed and left `title` unset: a bare `- toyapi#1` with
   * nothing before the dash would read as broken, not as "no title". */
  protected nameText(item: WorkItemEntry): string {
    return item.title?.trim() || '—';
  }

  /** Which idiom an entry renders in, discriminated by the wire's `hub_source` flag —
   * every other source a pointer can carry is an operator-configured forge.
   * Pinned by `chunk-issue-list.spec.ts`'s "a successfully fetched hub entry on a terminal
   * chunk still renders the hub idiom — author alone is enough", "an errored hub entry
   * still routes in-app — web_url discriminates the idiom, never author alone" and "an
   * errored hub entry with no live chunk holder still renders the hub idiom — source
   * discriminates, not author or web_url". */
  protected isHubEntry(item: WorkItemEntry): boolean {
    return item.hub_source === true;
  }

  /** Only a relative hub address belongs to this app's router and project scope. */
  protected isInAppRef(item: WorkItemEntry): boolean {
    return this.isHubEntry(item) && (item.web_url === null || !/^(?:[a-z][a-z\d+.-]*:|\/\/)/i.test(item.web_url));
  }

  /** A stated priority's badge tone, or `null` when the item states none. */
  protected priorityTone(item: WorkItemEntry): Tone | null {
    return item.stated_priority ? PRIORITY_TONE(openWord(item.stated_priority)) : null;
  }

  protected priorityLabel(item: WorkItemEntry): string {
    return item.stated_priority ? openWord(item.stated_priority) : '';
  }

  /** A `user`-authored item's legible name — the resolved login, falling back to the
   * bare id only when the hub source could not resolve one (a deleted user). */
  protected userLabel(author: WorkItemAuthorView): string {
    return author.login ?? author.user_id ?? 'someone';
  }

  /** A `fleet`-authored item's proposing runner, by display name. */
  protected runnerParts(author: WorkItemAuthorView): readonly NamePart[] {
    return author.runner_id
      ? runnerDisplayParts(author.runner_id, author.runner_name, this.runnerHosts().get(author.runner_id))
      : [{ text: 'unknown' }];
  }

  /** Whether `item`'s section reads open right now — the operator's own
   * toggle when they have made one, else the default rule: expanded alone,
   * collapsed among siblings. */
  protected isExpanded(item: WorkItemEntry): boolean {
    const override = this.expandedOverrides().get(this.keyFor(item));
    return override ?? this.items().length === 1;
  }

  /** Records the operator's toggle for `item`, leaving every other section's
   * own state (default or already-toggled) untouched. */
  protected setExpanded(item: WorkItemEntry, expanded: boolean): void {
    const next = new Map(this.expandedOverrides());
    next.set(this.keyFor(item), expanded);
    this.expandedOverrides.set(next);
  }
}
