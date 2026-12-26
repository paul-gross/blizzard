import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';
import { KitButton } from 'fleet/kit';
import { hostMove, type HostMove } from './fleet-page.model';

@Component({
  selector: 'app-host-move-buttons',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitButton],
  templateUrl: './host-move-buttons.html',
})
export class HostMoveButtons {
  readonly ids = input.required<readonly string[]>();
  readonly index = input.required<number>();
  readonly name = input.required<string>();
  readonly moving = input.required<boolean>();
  readonly move = output<HostMove>();

  protected step(delta: number): void {
    const move = hostMove(this.ids(), this.index(), this.index() + delta);
    if (move && !this.moving()) this.move.emit(move);
  }
}
