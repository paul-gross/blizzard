import { firstRowToOpen } from '../../core/first-row';

/** What the projects list knows when deciding which project to open on a bare `/setup/projects`. */
export interface ProjectToOpenInput {
  /** The project the URL names, `null` on the bare route. */
  readonly selected: string | null;
  /** The lensed project's id, `null` on All. */
  readonly lensId: string | null;
  /** The listed projects' ids, in list order. */
  readonly rows: readonly string[];
  /** Whether the projects read has answered. */
  readonly settled: boolean;
  readonly mobile: boolean;
}

/** The project to open when the URL names none, on desktop only: the lensed one under a lens, else the first listed.
 * A phone stays on the list, lensed or not, so its Back always reaches every project. `null` when nothing should
 * move. */
export function projectToOpen(input: ProjectToOpenInput): string | null {
  if (input.selected !== null || input.mobile) return null;
  if (input.lensId !== null) return input.lensId;
  return firstRowToOpen(input.selected, input.rows, input.settled, input.mobile);
}

/** The lens a newly created project opens in: its own under a lens, so the rest of the console — the board and the
 * lens-scoped counts — turns to the project just set up; `null` on All. */
export function createdProjectLens(lensed: boolean, slug: string): string | null {
  return lensed ? slug : null;
}
