import { ChangeDetectionStrategy, Component } from '@angular/core';
import { RouterOutlet } from '@angular/router';

import { SettingsTabs } from './settings-tabs';

/**
 * The `/settings` route — the Settings group's tab row ({@link SettingsTabs}) over the routed view: account, hub
 * settings, or members. It sets the views' shared `--settings-column` width and adds no padding of its own; each view
 * pads itself.
 */
@Component({
  selector: 'app-settings-shell',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [RouterOutlet, SettingsTabs],
  templateUrl: './settings-shell.html',
  styleUrl: './settings-shell.css',
})
export class SettingsShell {}
