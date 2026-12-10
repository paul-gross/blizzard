import { ChangeDetectionStrategy, Component, input, signal } from '@angular/core';
import { KitAccordionGroup } from '../../kit/kit-accordion-group';
import { KitAccordionSection } from '../../kit/kit-accordion-section';

/**
 * The shell a structurally-rendered artifact sits in: the structured reading, with
 * the artifact's own verbatim content one click away in a collapsed accordion section beneath it.
 *
 * The verbatim record is not optional chrome. Every structured reading in this
 * directory is produced by a hand-maintained mirror of a Python shape that nothing
 * regenerates (`parse-finding-delta.ts`, `parse-finding-survey.ts`), so the reading
 * can be wrong or incomplete; an operator verifying what the agent actually published
 * needs the bytes, not only this app's interpretation of them. Owning that here — not
 * once per shape — is what keeps the two from drifting on the toggle's wording,
 * placement, or its default.
 *
 * Starts collapsed: the structured view is the reason these components exist, and it
 * always renders. The raw section opens beneath it, and its `<pre>` is built only while
 * the section is open.
 *
 * Presentational only, with no knowledge of the shape it wraps — the structured body
 * is projected content and `raw` is a plain input.
 */
@Component({
  selector: 'fleet-chunk-artifact-raw-disclosure',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAccordionGroup, KitAccordionSection],
  templateUrl: './chunk-artifact-raw-disclosure.html',
  styleUrl: './chunk-artifact-raw-disclosure.css',
})
export class ChunkArtifactRawDisclosure {
  /** The artifact's own verbatim content — what the section reveals. */
  readonly raw = input.required<string>();

  /** The root the two handles this component renders derive from (`-raw-toggle` on the section,
   * `-raw` on the `<pre>`) — supplied by the parent, which already roots its own handles under the
   * mount's testid so two mounts never collide. */
  readonly testid = input.required<string>();

  protected readonly rawOpen = signal(false);
}
