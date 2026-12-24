/** A date's turns as they are written: `/dates/{id}/stream`, ended by its `done` event. */
import { useCallback, useRef, useState } from 'react';
import EventSource from 'react-native-sse';

import { API_URL } from '../api/client';
import type { components } from '../api/schema';
import { authStore } from '../auth/store';
import { useForegroundEffect } from './foreground';

const RETRY_MS = 5_000;

export type Turn = components['schemas']['TurnView'];

type Handlers = {
  onTurn(turn: Turn): void;
  /** `done`, `aborted` or `failed`. */
  onDone(status: string): void;
  /** The server will not give this stream to us. */
  onRefused(): void;
};

/** Streams the turns after index `after`. Returns a function that closes the stream. */
export function openDateStream(dateId: number, after: number, handlers: Handlers): () => void {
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
    const es = new EventSource<'done'>(`${API_URL}/dates/${dateId}/stream?after=${after}`, {
      headers: { Authorization: `Bearer ${token}` },
    }) as EventSource<'done'> & { interval?: number };
    es.addEventListener('message', (event) => {
      if (!event.data) return;
      const turn = JSON.parse(event.data) as Turn;
      after = turn.idx;
      handlers.onTurn(turn);
    });
    es.addEventListener('done', (event) => {
      disconnect();
      handlers.onDone(JSON.parse(event.data ?? '{}').status);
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

/** The turns so far and, once the date has ended, its status. Live only while in front. */
export function useDateStream(dateId: number) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [status, setStatus] = useState<string | null>(null);
  const last = useRef(-1);
  const ended = useRef(false);

  useForegroundEffect(
    useCallback(() => {
      if (ended.current) return;
      const end = (result: string) => {
        ended.current = true;
        setStatus(result);
      };
      return openDateStream(dateId, last.current, {
        onTurn: (turn) => {
          if (turn.idx <= last.current) return;
          last.current = turn.idx;
          setTurns((seen) => [...seen, turn]);
        },
        onDone: end,
        onRefused: () => end('failed'),
      });
    }, [dateId]),
  );

  return { turns, status };
}
