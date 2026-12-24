/** A server list shown on a tab: loaded again while in front, and after each action. */
import { useCallback, useRef, useState } from 'react';

import { useSubmit } from '../onboarding/submit';
import { usePoll } from '../realtime/foreground';
import { actOnItem, type Action } from './drop';

const POLL_MS = 10_000; // drops and trailers are finished by the laptop in its own time

export function useRemote<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T>();
  const [offline, setOffline] = useState(false);
  // Only the latest request is shown: a slow one sent before an action is dropped.
  const latest = useRef(0);
  const { busy, failure, submit } = useSubmit('consents');

  const reload = useCallback(() => {
    const asked = ++latest.current;
    load().then(
      (next) => {
        if (asked !== latest.current) return;
        setData(next);
        setOffline(false);
      },
      () => asked === latest.current && setOffline(true),
    );
  }, [load]);
  usePoll(reload, POLL_MS);

  const act = (itemId: number, action: Action) =>
    submit(async () => {
      try {
        await actOnItem(itemId, action);
      } finally {
        reload(); // an item refused as gone leaves the list too
      }
    });

  return { data, offline, reload, act, busy, failure };
}
