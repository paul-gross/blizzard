import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { KitMark } from './kit-mark';

@Component({
  selector: 'fleet-test-host',
  imports: [KitMark],
  template: `<fleet-kit-mark [emoji]="emoji()" [iconUrl]="icon()" (imageLoaded)="loaded = $event" />`,
})
class TestHost {
  readonly emoji = signal<string | null>(null);
  readonly icon = signal<string | null>(null);
  loaded: string | null = null;
}

describe('KitMark', () => {
  beforeEach(() => TestBed.configureTestingModule({ imports: [TestHost], providers: [provideZonelessChangeDetection()] }));

  it('renders nothing without an emoji or an icon', async () => {
    const fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('.mark')).toBeNull();
  });

  it('renders the image with empty alt when only an icon is given', async () => {
    const fixture = TestBed.createComponent(TestHost);
    fixture.componentInstance.icon.set('/icon.png');
    await fixture.whenStable();
    const img = (fixture.nativeElement as HTMLElement).querySelector('img.mark');
    expect(img?.getAttribute('alt')).toBe('');
    expect(img?.getAttribute('src')).toBe('/icon.png');
    expect(fixture.componentInstance.loaded).toBeNull();
    img?.dispatchEvent(new Event('load'));
    expect(fixture.componentInstance.loaded).toBe('/icon.png');
  });

  it('prefers the emoji over the icon, as a decorative span', async () => {
    const fixture = TestBed.createComponent(TestHost);
    fixture.componentInstance.emoji.set('🔥');
    fixture.componentInstance.icon.set('/icon.png');
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const mark = root.querySelector('span.mark');
    expect(mark?.textContent).toBe('🔥');
    expect(mark?.getAttribute('aria-hidden')).toBe('true');
    expect(root.querySelector('img')).toBeNull();
  });
});
