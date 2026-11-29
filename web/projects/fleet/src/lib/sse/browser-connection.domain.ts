import type { SseStatus } from './sse.service';

/** The browser's connection to the daemon that serves the app, as one verdict over its live stream and primary read. */
export type BrowserConnection = 'refused' | 'offline' | 'reconnecting' | 'connecting' | 'ok';

/** The settled state of the app's primary read of its daemon. */
export type PrimaryReadState = 'pending' | 'error' | 'ok';

/** A read's {@link PrimaryReadState} from its pending and failed flags and the count of failures it has settled. A
 * read that has only ever failed turns pending again on each refetch, and stays `error` through it. */
export function primaryReadState(isPending: boolean, isError: boolean, errorCount: number): PrimaryReadState {
  if (isError || (isPending && errorCount > 0)) return 'error';
  return isPending ? 'pending' : 'ok';
}

/** The one verdict every browser-connection indicator answers to. A failed read outranks a retrying stream, so a
 * reconnect never hides it. */
export function browserConnection(stream: SseStatus, authFailed: boolean, read: PrimaryReadState): BrowserConnection {
  if (authFailed) return 'refused';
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

/** A verdict's label. */
export function browserConnectionLabel(connection: BrowserConnection): string {
  return LABELS[connection];
}
