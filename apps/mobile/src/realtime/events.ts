import { AppState } from 'react-native';
import EventSource from 'react-native-sse';

import { API_URL, api } from '../api/client';
import { authStore } from '../auth/store';
import { parse, SILENCE_MS } from './stream';

const HEARTBEAT_MS = 30_000;
const RETRY_MS = 5_000;

export type ActivityEvent = { id: string | null; data: unknown };

/** Fields react-native-sse uses but does not declare. */
type Internals = { lastEventId: string | null; interval: number };

const listeners = new Set<(event: ActivityEvent) => void>();
let lastEventId: string | null = null;
let lastEventOwner: string | null = null;

/** Be told about each activity event. Returns a function that unsubscribes. */
export function onActivity(listener: (event: ActivityEvent) => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/**
 * Keeps one EventSource on /events and a presence heartbeat while the app is in the
 * foreground. Returns a function that stops both.
 */
export function startRealtime(): () => void {
  type Source = EventSource<'ping'> & Internals;
  let source: Source | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let heartbeat: ReturnType<typeof setInterval> | undefined;
  let silent: ReturnType<typeof setTimeout> | undefined;

  /** Called for each sign of life; after too long without one, connects again. */
  function heard() {
    clearTimeout(silent);
    silent = setTimeout(() => {
      disconnect();
      connect();
    }, SILENCE_MS);
  }

  function connect() {
    const token = authStore.getState().token;
    if (!token) return;
    if (token !== lastEventOwner) {
      lastEventOwner = token;
      lastEventId = null;
    }
    const es = new EventSource<'ping'>(`${API_URL}/events`, {
      headers: { Authorization: `Bearer ${token}` },
    }) as Source;
    // The library sends Last-Event-ID from this field. Passing it as a header as well
    // would send it twice when the library reconnects by itself.
    es.lastEventId = lastEventId;
    es.addEventListener('ping', heard);
    es.addEventListener('message', (event) => {
      heard();
      const data = event.data && parse(event.data);
      if (!data) return;
      const activity = { id: event.lastEventId, data };
      listeners.forEach((listener) => listener(activity));
    });
    // A clean end of stream is retried by the library. Errors are retried here.
    es.addEventListener('error', (event) => {
      disconnect();
      if (event.type === 'error' && event.xhrStatus === 401) {
        if (authStore.getState().token === token) authStore.getState().signOut();
      } else {
        retry = setTimeout(connect, RETRY_MS);
      }
    });
    source = es;
    heard();
  }

  function disconnect() {
    clearTimeout(retry);
    clearTimeout(silent);
    if (!source) return;
    lastEventId = source.lastEventId;
    source.interval = 0; // or the library may still schedule its own reconnect
    source.removeAllEventListeners();
    source.close();
    source = null;
  }

  const beat = () => void api.POST('/me/heartbeat').catch(() => {}); // offline is fine

  function resume() {
    if (heartbeat) return;
    connect();
    beat();
    heartbeat = setInterval(beat, HEARTBEAT_MS);
  }

  function pause() {
    clearInterval(heartbeat);
    heartbeat = undefined;
    disconnect();
  }

  const subscription = AppState.addEventListener('change', (state) => {
    if (state === 'active') resume();
    if (state === 'background') pause();
  });
  if (AppState.currentState !== 'background') resume();

  return () => {
    subscription.remove();
    pause();
  };
}
