import type { SseStatus } from './sse.service';

/** The browser's connection to the daemon that serves the app, as one verdict over its live stream and primary read. */
export type BrowserConnection = 'refused' | 'offline' | 'reconnecting' | 'connecting' | 'ok';

/** The settled state of the app's primary read of its daemon. */
export type PrimaryReadState = 'pending' | 'error' | 'ok';

/** A read's {@link PrimaryReadState} from its pending and failed flags. */
export function primaryReadState(isPending: boolean, isError: boolean): PrimaryReadState {
  if (isError) return 'error';
  return isPending ? 'pending' : 'ok';
}

/** Whether the daemon refused the live stream (a `401`). */
export function streamRefused(authFailed: boolean): boolean {
  return authFailed;
}

/** The verdict, first match winning: a refusal; a failed primary read or a closed stream; a retrying stream; a
 * pending read or a stream not yet open; otherwise `ok`. A failed read outranks a retry, so a reconnect never hides it. */
export function browserConnection(stream: SseStatus, authFailed: boolean, read: PrimaryReadState): BrowserConnection {
  if (streamRefused(authFailed)) return 'refused';
  if (read === 'error' || stream === 'closed') return 'offline';
  if (stream === 'reconnecting') return 'reconnecting';
  if (read === 'pending' || stream === 'idle') return 'connecting';
  return 'ok';
}

const LABELS: Readonly<Record<BrowserConnection, string>> = {
  refused: 'unauthorized',
  offline: 'offline',
  reconnecting: 'reconnecting…',
  connecting: 'connecting…',
  ok: 'ok',
};

/** The label both apps show for a verdict. */
export function browserConnectionLabel(connection: BrowserConnection): string {
  return LABELS[connection];
}
