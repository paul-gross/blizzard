import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import type { CliHint } from './config-cli.model';

/** Labelled CLI commands, one per line, each wrapping rather than overflowing. Presentational. */
@Component({
  selector: 'app-config-cli-hints',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './config-cli-hints.html',
  styleUrl: './config-cli-hints.css',
})
export class ConfigCliHints {
  readonly hints = input.required<readonly CliHint[]>();
  readonly testid = input.required<string>();
}
