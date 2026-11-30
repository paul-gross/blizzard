import { InjectionToken } from '@angular/core';

/**
 * Provided by `KitDialog` to everything it projects, so a part can tell it sits in a dialog without importing the
 * dialog itself — and so without pulling the dialog's `@angular/cdk/a11y` focus trap into a light entry's footprint.
 */
export const KIT_DIALOG_HOST = new InjectionToken<true>('KIT_DIALOG_HOST');
