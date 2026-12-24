import { ErrorHandler, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';

import type { EscalationDetail } from './escalation.model';
import { ChunkEscalation } from './chunk-escalation';

/** An escalation carrying both forms — the runner-composed shape. */
const WRAPPED_DETAIL: EscalationDetail = {
  escalation: {
    epoch: 3,
    takeover_command:
      'cd /work/ch_01esc00000000000000000000000 && claude --resume se_01',
    wrapped_takeover_command:
      'winter runner takeover ch_01esc00000000000000000000000 --dir /var/lib/blizzard/runner',
    cause: null,
    detail: null,
  },
};

/** An escalation carrying only the raw field, populated with a runnable resume
 * command — the shape of a row stored before the wrapped column existed, or written
 * by a runner that could not compose the wrapped form
 * (`blizzard-context:/domain/humans/escalation.md` §What each origin carries). */
const RAW_ONLY_DETAIL: EscalationDetail = {
  ...WRAPPED_DETAIL,
  escalation: {
    epoch: 3,
    takeover_command:
      'cd /work/ch_01esc00000000000000000000000 && claude --resume se_01',
    wrapped_takeover_command: '',
    cause: null,
    detail: null,
  },
};

/** An escalation carrying only the raw field, populated with operator guidance prose
 * rather than a runnable command — the hub-authored, cross-graph-unresolvable shape
 * (`blizzard-context:/domain/humans/escalation.md` §What each origin carries). The hub never composes a
 * wrapped form. */
const PROSE_ONLY_DETAIL: EscalationDetail = {
  ...WRAPPED_DETAIL,
  escalation: {
    epoch: 3,
    takeover_command:
      'cross-graph target `review` names no enabled graph — mint a graph named `review` ' +
      '(or edit the choice), then requeue this chunk',
    wrapped_takeover_command: '',
    cause: null,
    detail: null,
  },
};

/** An escalation carrying neither form — no session was ever parked for it, so there
 * is nothing to take over. */
const NO_COMMAND_DETAIL: EscalationDetail = {
  ...WRAPPED_DETAIL,
  escalation: {
    epoch: 3,
    takeover_command: '',
    wrapped_takeover_command: '',
    cause: null,
    detail: null,
  },
};

/** A chunk with no open escalation at all — the common, healthy case. */
const NO_ESCALATION_DETAIL: EscalationDetail = {
  ...WRAPPED_DETAIL,
  escalation: null,
};

async function render(detail: EscalationDetail, extraProviders: unknown[] = []) {
  await TestBed.configureTestingModule({
    imports: [ChunkEscalation],
    providers: [provideZonelessChangeDetection(), ...extraProviders],
  }).compileComponents();
  const fixture = TestBed.createComponent(ChunkEscalation);
  fixture.componentRef.setInput('detail', detail);
  await fixture.whenStable();
  return fixture;
}

describe('ChunkEscalation', () => {
  let originalClipboardDescriptor: PropertyDescriptor | undefined;

  beforeEach(() => {
    originalClipboardDescriptor = Object.getOwnPropertyDescriptor(
      globalThis.navigator,
      'clipboard',
    );
  });

  afterEach(() => {
    if (originalClipboardDescriptor) {
      Object.defineProperty(
        globalThis.navigator,
        'clipboard',
        originalClipboardDescriptor,
      );
    } else {
      delete (globalThis.navigator as { clipboard?: Clipboard }).clipboard;
    }
  });

  it('renders nothing when the chunk carries no open escalation', async () => {
    const fixture = await render(NO_ESCALATION_DETAIL);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="escalation"]')).toBeNull();
  });

  it('renders the wrapped command as primary with the raw command in a collapsed fallback', async () => {
    const fixture = await render(WRAPPED_DETAIL);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="escalation"]')).not.toBeNull();
    expect(
      el.querySelector('[data-testid="takeover-command"]')?.textContent,
    ).toContain(
      'winter runner takeover ch_01esc00000000000000000000000 --dir /var/lib/blizzard/runner',
    );
    // The wrapped branch's own hint text — the socket/service-account warning
    // `docs/deployment/chunk-operations.md` calls load-bearing — was never asserted by any spec case.
    expect(el.querySelector('.esc-hint')?.textContent).toContain(
      "Run as the runner's service account",
    );
    const fallback = el.querySelector<HTMLElement>(
      '[data-testid="takeover-command-raw-fallback"]',
    );
    expect(fallback).not.toBeNull();
    const head = fallback!.querySelector<HTMLElement>('[data-testid="accordion-section-head"]')!;
    expect(head.getAttribute('aria-expanded')).toBe('false');
    expect(fallback?.querySelector('[data-testid="takeover-command-raw"]')).toBeNull();
    head.click();
    await fixture.whenStable();
    await fixture.whenStable();
    expect(head.getAttribute('aria-expanded')).toBe('true');
    expect(fallback?.textContent).toContain(
      'cd /work/ch_01esc00000000000000000000000 && claude --resume se_01',
    );
  });

  it('renders no command box or copy button, with a distinct message, when the escalation carries neither form', async () => {
    const fixture = await render(NO_COMMAND_DETAIL);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="escalation"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="takeover-command"]')).toBeNull();
    expect(el.querySelector('[data-testid="copy-takeover"]')).toBeNull();
    expect(
      el.querySelector('[data-testid="takeover-command-raw-fallback"]'),
    ).toBeNull();
    expect(
      el.querySelector('[data-testid="no-command-hint"]')?.textContent,
    ).toContain('no composed command for this escalation');
  });

  it('renders a raw-only runnable command as the primary copyable command, with no fallback disclosure', async () => {
    const fixture = await render(RAW_ONLY_DETAIL);
    const el = fixture.nativeElement as HTMLElement;
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(globalThis.navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });

    expect(el.querySelector('[data-testid="escalation"]')).not.toBeNull();
    expect(
      el.querySelector('[data-testid="takeover-command"]')?.textContent,
    ).toContain(
      'cd /work/ch_01esc00000000000000000000000 && claude --resume se_01',
    );
    expect(
      el.querySelector('[data-testid="takeover-command-raw-fallback"]'),
    ).toBeNull();
    // Framed as the unwrapped field, not as a command to run — see the prose case below
    // for why this branch cannot claim runnability.
    expect(
      el.querySelector('[data-testid="unwrapped-hint"]')?.textContent,
    ).toContain('either a resume');

    el.querySelector<HTMLButtonElement>(
      '[data-testid="copy-takeover"]',
    )?.click();
    await fixture.whenStable();
    expect(writeText).toHaveBeenCalledWith(
      'cd /work/ch_01esc00000000000000000000000 && claude --resume se_01',
    );
  });

  it('renders hub-authored guidance prose under the same unwrapped framing, claiming no runnability', async () => {
    const fixture = await render(PROSE_ONLY_DETAIL);
    const el = fixture.nativeElement as HTMLElement;

    // The wire carries no discriminator between this and RAW_ONLY_DETAIL above, so the
    // branch is shared by construction: it stays copyable (an uncopyable command would be
    // a regression; copying prose is harmless) but tells nobody to run what it shows.
    expect(el.querySelector('[data-testid="escalation"]')).not.toBeNull();
    expect(
      el.querySelector('[data-testid="takeover-command"]')?.textContent,
    ).toContain('mint a graph named `review`');
    expect(el.querySelector('[data-testid="copy-takeover"]')).not.toBeNull();
    expect(
      el.querySelector('[data-testid="takeover-command-raw-fallback"]'),
    ).toBeNull();
    expect(
      el.querySelector('[data-testid="unwrapped-hint"]')?.textContent,
    ).not.toContain('Run the');
  });

  it('copies the wrapped command when it is primary, flipping the label and resetting it after the timeout', async () => {
    const fixture = await render(WRAPPED_DETAIL);
    const el = fixture.nativeElement as HTMLElement;
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(globalThis.navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    const button = el.querySelector<HTMLButtonElement>(
      '[data-testid="copy-takeover"]',
    );

    expect(button?.textContent).toContain('Copy');

    vi.useFakeTimers();
    try {
      button?.click();
      // Flushes the clipboard promise's microtask (which sets `copied`) alongside
      // any pending timers, then a synchronous CD pass renders it.
      await vi.advanceTimersByTimeAsync(0);
      fixture.detectChanges();

      expect(writeText).toHaveBeenCalledWith(
        'winter runner takeover ch_01esc00000000000000000000000 --dir /var/lib/blizzard/runner',
      );
      expect(button?.textContent).toContain('Copied');

      // The component's own timeout (see copyTakeover) is 1500ms.
      await vi.advanceTimersByTimeAsync(1600);
      fixture.detectChanges();
      expect(button?.textContent).toContain('Copy');
      expect(button?.textContent).not.toContain('Copied');
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not touch the clipboard or raise an application error when the clipboard API is unavailable', async () => {
    const handleError = vi.fn();
    const fixture = await render(WRAPPED_DETAIL, [
      { provide: ErrorHandler, useValue: { handleError } },
    ]);
    const el = fixture.nativeElement as HTMLElement;
    Object.defineProperty(globalThis.navigator, 'clipboard', {
      value: undefined,
      configurable: true,
    });
    const button = el.querySelector<HTMLButtonElement>(
      '[data-testid="copy-takeover"]',
    );

    button?.click();
    await fixture.whenStable();

    // A missing `if (!clipboard) return;` guard would call `.writeText` on
    // `undefined`, which Angular's own error handler swallows rather than letting
    // escape the DOM listener — `not.toThrow()` alone can't tell the two apart, so
    // this asserts the handler itself was never reached instead.
    expect(handleError).not.toHaveBeenCalled();
    expect(button?.textContent).toContain('Copy');
    expect(button?.textContent).not.toContain('Copied');
  });

  describe('cause sentence', () => {
    async function causeOf(cause: string | null, detail: string | null) {
      const fixture = await render({
        ...WRAPPED_DETAIL,
        escalation: { ...WRAPPED_DETAIL.escalation!, cause, detail },
      });
      const el = fixture.nativeElement as HTMLElement;
      return {
        sentence: el
          .querySelector('[data-testid="escalation-cause"]')
          ?.textContent?.trim(),
        detail:
          el
            .querySelector('[data-testid="escalation-detail"]')
            ?.textContent?.trim() ?? null,
      };
    }

    it('renders a hub-authored cause without mentioning a worker', async () => {
      const { sentence, detail } = await causeOf(
        'bounce-cap',
        'bounced 5 times at review',
      );
      expect(sentence).toBe('The chunk reached its bounce cap (epoch 3).');
      expect(sentence?.toLowerCase()).not.toContain('worker');
      expect(detail).toBe('bounced 5 times at review');
    });

    it('separates the sentence from the detail with a space', async () => {
      const fixture = await render({
        ...WRAPPED_DETAIL,
        escalation: {
          ...WRAPPED_DETAIL.escalation!,
          cause: 'bounce-cap',
          detail: 'bounced 5 times at review',
        },
      });
      const text = (fixture.nativeElement as HTMLElement).querySelector(
        '.esc-hint',
      )?.textContent;
      expect(text).toContain('(epoch 3). bounced 5 times at review');
    });

    it('keeps each line of the detail on its own line', async () => {
      const fixture = await render({
        ...WRAPPED_DETAIL,
        escalation: {
          ...WRAPPED_DETAIL.escalation!,
          cause: 'forge-auth',
          detail: 'Then run:\nwinter hub credential check c_1\nwinter hub chunk requeue ch_1',
        },
      });
      const detail = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="escalation-detail"]')!;
      expect(detail.textContent?.split('\n')).toHaveLength(3);
      expect(getComputedStyle(detail).whiteSpace).toBe('pre-line');
    });

    it.each([
      [
        'hub-action-missing',
        'hub node `deliver` names no action (its stored run: ./ship.sh)',
        'The hub node the chunk stands at names no action the hub can take (epoch 3).',
      ],
      [
        'hub-action-stuck',
        'hub node `deliver` action `land` was cut off at its 330s deadline in its last 3 turns',
        "The hub node's action was cut off at its deadline too many turns in a row (epoch 3).",
      ],
      [
        'unroutable-outcome',
        'hub node `deliver` answered `landed`, which no edge routes',
        "The hub node's answer has no edge to route the chunk on (epoch 3).",
      ],
      [
        'forge-auth',
        'blizzard/toy-api at https://api.github.com answered 401 Bad credentials',
        "The repository's forge refused the hub's credential (epoch 3).",
      ],
      [
        'forge-config',
        'blizzard/toy-api at https://api.github.com does not exist or cannot be seen with this credential',
        "The repository's forge could not find the repository with the hub's credential (epoch 3).",
      ],
      [
        'forge-capability-missing',
        'blizzard/toy-api at https://api.github.com does not offer checks.read',
        "The repository's forge does not offer what the hub node's action needs (epoch 3).",
      ],
      ['change-closed', 'repo#42 closed without merging', 'The change was closed without merging (epoch 3).'],
      ['branch-protected', 'repo: branch main: protected branch hook declined', 'The forge refused to update a protected branch (epoch 3).'],
      ['merge-method-refused', 'repo#42: allowed methods merge, rebase; merge: refused; rebase: incompatible', 'No allowed merge method could be used (epoch 3).'],
      ['park-timeout', 'repo#42 exceeded its 168 hour review timeout', 'The wait for the change to merge timed out (epoch 3).'],
    ])(
      'renders the hub-authored cause %s with its detail',
      async (cause, given, expected) => {
        const { sentence, detail } = await causeOf(cause, given);
        expect(sentence).toBe(expected);
        expect(sentence?.toLowerCase()).not.toContain('worker');
        expect(detail).toBe(given);
      },
    );

    it('renders a runner cause with its detail', async () => {
      const { sentence, detail } = await causeOf(
        'retries-exhausted',
        'judge failed 3 attempts',
      );
      expect(sentence).toBe('The worker exhausted its retries (epoch 3).');
      expect(detail).toBe('judge failed 3 attempts');
    });

    it('renders a harness-version-changed cause with the version and remedy its detail names', async () => {
      const given =
        'the OpenCode service reported version 3.0.0, outside >=2,<3; restart the runner to take it up' +
        ' — restart the runner on a supported release, then requeue (via spawn)';
      const { sentence, detail } = await causeOf('harness-version-changed', given);
      expect(sentence).toBe(
        "The runner refused to launch the worker on its harness's changed version (epoch 3).",
      );
      expect(detail).toBe(given);
    });

    it('renders a scratch-directory-refused cause with the directory its detail names', async () => {
      const given =
        'Scratch directory ownership mismatch: /scratch/r-abcd/l-wxyz — move or delete that directory, then requeue (via restart-resume)';
      const { sentence, detail } = await causeOf('scratch-directory-refused', given);
      expect(sentence).toBe(
        "The runner refused the job's scratch directory because it is not the one it created (epoch 3).",
      );
      expect(detail).toBe(given);
    });

    it("renders an escalate-choice cause naming no actor, with its detail", async () => {
      const given =
        'node `triage` took choice `unfulfillable`, which escalates for a human';
      const { sentence, detail } = await causeOf('escalate-choice', given);
      expect(sentence).toBe(
        'A choice the chunk took escalated it to a person (epoch 3).',
      );
      expect(detail).toBe(given);
    });

    it('renders a neutral sentence naming no actor when the cause is absent', async () => {
      const { sentence, detail } = await causeOf(null, null);
      expect(sentence).toBe('Escalated (epoch 3).');
      expect(detail).toBeNull();
    });

    it('renders an unrecognized cause as its raw value', async () => {
      const { sentence, detail } = await causeOf('future-cause', 'Further information');
      expect(sentence).toBe('Escalated: future-cause (epoch 3).');
      expect(detail).toBe('Further information');
    });

    it('renders missing checks as a human-readable cause with its detail', async () => {
      const { sentence, detail } = await causeOf('missing-checks', 'CI did not report any checks');
      expect(sentence).toBe('No CI checks were observed for the revision (epoch 3).');
      expect(detail).toBe('CI did not report any checks');
    });

    it.each(['constructor', 'toString', '__proto__', 'hasOwnProperty'])(
      'renders the inherited object key %s as its raw value, not an inherited member',
      async (cause) => {
        const { sentence } = await causeOf(cause, null);
        expect(sentence).toBe(`Escalated: ${cause} (epoch 3).`);
      },
    );

    it('renders the cause sentence in the raw-only and no-command branches too', async () => {
      for (const base of [RAW_ONLY_DETAIL, NO_COMMAND_DETAIL]) {
        TestBed.resetTestingModule();
        const fixture = await render({
          ...base,
          escalation: {
            ...base.escalation!,
            cause: 'migration-target-unresolvable',
          },
        });
        const el = fixture.nativeElement as HTMLElement;
        expect(
          el.querySelector('[data-testid="escalation-cause"]')?.textContent,
        ).toContain(
          "The chunk's migration target could not be resolved (epoch 3).",
        );
      }
    });
  });
});
