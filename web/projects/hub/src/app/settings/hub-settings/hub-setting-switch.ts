import { ChangeDetectionStrategy, Component, input, model } from '@angular/core';

/** An on/off switch: a `role="switch"` button with its state worded beside it. */
@Component({
  selector: 'app-hub-setting-switch',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './hub-setting-switch.html',
  styleUrl: './hub-setting-switch.css',
})
export class HubSettingSwitch {
  readonly checked = model(false);
  readonly disabled = input(false);
  readonly on = input('On');
  readonly off = input('Off');
  readonly ariaLabel = input<string | null>(null);
  readonly testid = input<string | null>(null);
}
