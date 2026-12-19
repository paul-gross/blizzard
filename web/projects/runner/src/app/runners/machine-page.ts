import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { KitLink, KitPanel } from 'fleet/kit';

import { LocalPauseControl } from './app-pause-control';
import { LocalSelftest } from './selftest';
import { LocalThrottle } from './throttle';

@Component({
  selector: 'app-machine-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitPanel, RouterLink, LocalPauseControl, LocalThrottle, LocalSelftest, KitLink],
  templateUrl: './machine-page.html',
})
export class MachinePage {
  private readonly route = inject(ActivatedRoute);
  private readonly params = toSignal(this.route.paramMap, { initialValue: this.route.snapshot.paramMap });
  protected readonly runnerId = computed(() => this.params().get('runnerId') ?? '');
}
