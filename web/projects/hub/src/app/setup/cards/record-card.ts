import { ChangeDetectionStrategy, Component, Directive, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { AppLink } from 'fleet/shell';
import { KitLink } from 'fleet/kit';

/** A card's left accent: grey by default; `ranked` reads the reorder tone, cyan. */
export type RecordCardAccent = 'default' | 'ranked';

/**
 * The board-card look every linked record shares — square, hairline border, a 3px left accent — with the record's
 * name (a link when `route` is given), a leading slot (`[recordCardLead]`, e.g. a reorder grip), a top-right actions
 * slot (`[recordCardActions]`), and the body below the name. Presentational.
 */
@Component({
  selector: 'app-record-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [AppLink, RouterLink, KitLink],
  templateUrl: './record-card.html',
  styleUrl: './record-card.css',
  host: {
    '[class.ranked]': "accent() === 'ranked'",
    '[attr.data-testid]': 'testid()',
  },
})
export class RecordCard {
  readonly name = input.required<string>();
  /** The router commands that open the record; `null` leaves the name plain. */
  readonly route = input<readonly string[] | null>(null);
  readonly accent = input<RecordCardAccent>('default');
  readonly testid = input<string | null>(null);
  readonly nameTestid = input<string | null>(null);
}

/** The inputs every typed record card passes through to its {@link RecordCard} shell. */
@Directive()
export abstract class TypedRecordCard {
  readonly accent = input<RecordCardAccent>('default');
  /** The card's root testid. */
  readonly testid = input<string | null>(null);
  readonly nameTestid = input<string | null>(null);
}
