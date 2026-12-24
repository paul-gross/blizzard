import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { compactRef, MarkedRunner, runnerBoardLabel, runnerBoardParts, runnerTitle, type RunnerBoardParts } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitPanel, KitRef } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';
import type { BoardQuestionPresentation } from './questions.domain';

/**
 * The open-questions rail's presentational half — the ask list
 * and the click-to-open row. Renders exactly the questions it is handed;
 * injects no query.
 *
 * Its test handles are `rail-`prefixed because the chunk detail dock renders the
 * *same* chunk's ask at the same time, under `open-question` / `question-text`. Two
 * components sharing a handle makes a browser test's locator ambiguous — it matches
 * both and fails strict-mode — so the rail names its own.
 */
@Component({
  selector: 'app-questions-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitPanel, KitSelectList, KitSelectRow, KitRef, MarkedRunner],
  templateUrl: './questions-view.html',
  styleUrl: './questions-view.css',
})
export class QuestionsPanelView {
  /** Each runner's host name by runner id — a runner the map omits shows no host. */
  readonly runnerHosts = input<ReadonlyMap<string, string>>(new Map());

  /** Every open ask across the fleet. */
  readonly questions = input.required<readonly BoardQuestionPresentation[]>();

  /** The questions query's async state (AC 3). */
  readonly state = input.required<KitAsyncStateValue>();

  /** Emitted with a chunk id when an ask is activated — opens it in the detail panel. */
  readonly selectChunk = output<string>();

  /** The list's `value`: a rail opens a chunk rather than holding a selection, so no row is ever the open one. */
  protected readonly noRowOpen = null as string | null;

  /** A row's value is its own id (one chunk can hold several), so open the chunk it belongs to. */
  protected open(id: string): void {
    const row = this.questions().find((r) => r.question_id === id);
    if (row !== undefined) this.selectChunk.emit(row.chunk_id);
  }

  protected shortId(chunkId: string): string {
    return compactRef(chunkId);
  }

  /** The asking runner's host and name, held apart so each clips on its own, as the board's do. */
  protected runner(question: BoardQuestionPresentation): RunnerBoardParts {
    return runnerBoardParts(question.runner_id, question.runner_name, this.runnerHosts().get(question.runner_id));
  }

  /** The row in words. It replaces the row's content for a screen reader, so it spells the runner out. */
  protected rowLabel(question: BoardQuestionPresentation): string {
    return `Open chunk ${compactRef(question.chunk_id)} to answer its question, asked by ${runnerBoardLabel(this.runner(question))}`;
  }

  /** The asking runner's tooltip — its full display name, then its id. */
  protected runnerTooltip(question: BoardQuestionPresentation): string {
    return runnerTitle(question.runner_id, question.runner_name, this.runnerHosts().get(question.runner_id));
  }
}
