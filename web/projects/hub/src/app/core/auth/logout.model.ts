import { errorMessage } from 'fleet/shell';

/** A failed log out as its error line reads, `null` while there is none. */
export function logoutErrorText(error: unknown): string | null {
  return error === null || error === undefined ? null : errorMessage(error, 'Log out failed');
}
