/** One terminal command the board shows, with the words that introduce it. */
export interface CommandHint {
  readonly label: string;
  readonly command: string;
  /** Whether it runs as shown; `false` while it holds a placeholder. */
  readonly runnable: boolean;
  /** What fills each target the board does not know, one sentence each. */
  readonly needs: readonly string[];
}
