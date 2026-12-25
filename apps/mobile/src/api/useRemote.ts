/** A server list shown on a tab: loaded again while in front, and after each action. */
import { useCallback, useRef, useState } from 'react';

import { failureOf, useSubmit } from '../onboarding/submit';
import { usePoll } from '../realtime/foreground';
import { actOnItem, type Action } from './drop';

const POLL_MS = 10_000; // drops and trailers are finished by the laptop in its own time

/** `perform` is what `act` does with the id it is given. */
export function useRemote<T>(
  load: () => Promise<T>,
  perform: (id: number, action: Action) => Promise<unknown> = actOnItem,
) {
  const [data, setData] = useState<T>();
  const [problem, setProblem] = useState<string | null>(null); // why the last load failed
  // Only the latest request is shown: a slow one sent before an action is dropped.
  const latest = useRef(0);
  const { busy, failure, submit } = useSubmit();

  const reload = useCallback(() => {
    const asked = ++latest.current;
    load().then(
      (next) => {
        if (asked !== latest.current) return;
        setData(next);
        setProblem(null);
      },
      (error) => asked === latest.current && setProblem(failureOf(error).message),
    );
  }, [load]);
  usePoll(reload, POLL_MS);

  const act = (id: number, action: Action) =>
    submit(async () => {
      try {
        await perform(id, action);
      } finally {
        reload(); // an item refused as gone leaves the list too
      }
    });

  return { data, problem, reload, act, busy, failure };
}
