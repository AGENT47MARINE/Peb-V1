/** A date's turns as they are written: `/dates/{id}/stream`, ended by its `done` event. */
import { useCallback, useRef, useState } from 'react';
import type { components } from '../api/schema';
import { useForegroundEffect } from './foreground';
import { openStream } from './stream';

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
  return openStream(() => `/dates/${dateId}/stream?after=${after}`, {
    onData(data) {
      const turn = data as Turn;
      after = turn.idx;
      handlers.onTurn(turn);
    },
    onDone: ({ status }) => handlers.onDone(status),
    onRefused: handlers.onRefused,
  });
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
