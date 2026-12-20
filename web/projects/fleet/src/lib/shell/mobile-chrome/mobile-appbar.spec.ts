import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { MobileAppbar } from './mobile-appbar';

@Component({
  selector: 'fleet-appbar-slot-host',
  imports: [MobileAppbar],
  template: `
    <fleet-mobile-appbar testid="appbar" label="Winter Fleet hub loading">
      <span fleetMobileTrailing data-testid="slot-trailing">t</span>
      <span fleetMobileStatus data-testid="slot-status">s</span>
      <span fleetMobileTitle data-testid="slot-title">title</span>
    </fleet-mobile-appbar>
  `,
})
class SlotHost {}

async function render() {
  await TestBed.configureTestingModule({
    imports: [SlotHost],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(SlotHost);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('MobileAppbar', () => {
  it('draws the brand mark and wordmark in a header carrying its testid and accessible name', async () => {
    const el = await render();
    const bar = el.querySelector('header.mt-appbar')!;
    expect(bar.getAttribute('data-testid')).toBe('appbar');
    expect(bar.getAttribute('aria-label')).toBe('Winter Fleet hub loading');
    expect(bar.querySelector('fleet-brand-mark')).not.toBeNull();
    expect(bar.querySelector('.word')?.textContent).toBe('winter hub');
  });

  it('projects the title after the wordmark, the status after the spacer, and the trailing slot last', async () => {
    const bar = (await render()).querySelector('header.mt-appbar')!;
    const children = [...bar.children];
    const at = (selector: string): number => children.findIndex((c) => c.matches(selector));
    expect(at('[data-testid="slot-title"]')).toBe(at('.word') + 1);
    expect(at('[data-testid="slot-status"]')).toBe(at('.spacer') + 1);
    expect(at('[data-testid="slot-trailing"]')).toBe(children.length - 1);
  });

  it('renders no menu', async () => {
    expect((await render()).querySelector('fleet-kit-menu')).toBeNull();
  });
});
