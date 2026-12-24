/** One server-sent stream that ends with a `done` event. */
import EventSource from 'react-native-sse';

import { API_URL } from '../api/client';
import { authStore } from '../auth/store';

const RETRY_MS = 5_000;
/** The server sends `ping` every 15 s, so a stream this quiet is dead. */
export const SILENCE_MS = 40_000;

/** An event's data, or nothing if it is not a JSON object. */
export function parse(data: string): object | undefined {
  try {
    const value: unknown = JSON.parse(data);
    return value && typeof value === 'object' ? value : undefined;
  } catch {
    return undefined;
  }
}

type Handlers = {
  /** The data of each unnamed event. */
  onData(data: unknown): void;
  /** The data of the `done` event, after which the stream is closed for good. */
  onDone(data: { status: string }): void;
  /** The server will not give this stream to us. */
  onRefused(): void;
};

/**
 * `path` is asked for again on each reconnect, so it can resume after what was seen.
 * Returns a function that closes the stream.
 */
export function openStream(path: () => string, handlers: Handlers): () => void {
  type Source = EventSource<'done' | 'ping'> & { interval?: number };
  let source: Source | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let silent: ReturnType<typeof setTimeout> | undefined;

  /** Called for each sign of life; after too long without one, connects again. */
  function heard() {
    clearTimeout(silent);
    silent = setTimeout(() => {
      disconnect();
      connect();
    }, SILENCE_MS);
  }

  function disconnect() {
    clearTimeout(retry);
    clearTimeout(silent);
    if (!source) return;
    source.interval = 0; // or the library may still schedule its own reconnect
    source.removeAllEventListeners();
    source.close();
    source = null;
  }

  function connect() {
    const token = authStore.getState().token;
    if (!token) return;
    const es = new EventSource<'done' | 'ping'>(API_URL + path(), {
      headers: { Authorization: `Bearer ${token}` },
    }) as Source;
    es.addEventListener('ping', heard);
    es.addEventListener('message', (event) => {
      heard();
      const data = event.data && parse(event.data);
      if (data) handlers.onData(data);
    });
    es.addEventListener('done', (event) => {
      disconnect();
      const data = parse(event.data ?? '') as { status: string } | undefined;
      handlers.onDone(data ?? { status: 'failed' });
    });
    es.addEventListener('error', (event) => {
      disconnect();
      const status = event.type === 'error' ? event.xhrStatus : 0;
      if (status === 401) {
        if (authStore.getState().token === token) authStore.getState().signOut();
      } else if (status >= 400 && status < 500) {
        handlers.onRefused();
      } else {
        retry = setTimeout(connect, RETRY_MS);
      }
    });
    source = es;
    heard();
  }

  connect();
  return disconnect;
}
