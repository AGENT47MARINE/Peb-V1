/** The activity events heard since signing in. The server has no route that lists old ones. */
import { create } from 'zustand';

import { onActivity } from './events';

const KEPT = 100;

export type Activity = { id: number; kind: string; payload: Record<string, unknown> };

export const feedStore = create<{ events: Activity[] }>(() => ({ events: [] }));

/** Starts an empty feed, newest first. Returns a function that stops it. */
export function startFeed(): () => void {
  feedStore.setState({ events: [] });
  return onActivity(({ data }) => {
    const next = data as Activity;
    feedStore.setState(({ events }) =>
      events.some((seen) => seen.id === next.id)
        ? { events }
        : { events: [next, ...events].slice(0, KEPT) },
    );
  });
}
