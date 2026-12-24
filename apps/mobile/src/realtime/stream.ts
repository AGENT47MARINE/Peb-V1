/** One server-sent stream that ends with a `done` event. */
import EventSource from 'react-native-sse';

import { API_URL } from '../api/client';
import { authStore } from '../auth/store';

const RETRY_MS = 5_000;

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
  let source: (EventSource<'done'> & { interval?: number }) | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;

  function disconnect() {
    clearTimeout(retry);
    if (!source) return;
    source.interval = 0; // or the library may still schedule its own reconnect
    source.removeAllEventListeners();
    source.close();
    source = null;
  }

  function connect() {
    const token = authStore.getState().token;
    if (!token) return;
    const es = new EventSource<'done'>(API_URL + path(), {
      headers: { Authorization: `Bearer ${token}` },
    }) as EventSource<'done'> & { interval?: number };
    es.addEventListener('message', (event) => {
      if (event.data) handlers.onData(JSON.parse(event.data));
    });
    es.addEventListener('done', (event) => {
      disconnect();
      handlers.onDone(JSON.parse(event.data ?? '{}'));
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
  }

  connect();
  return disconnect;
}
