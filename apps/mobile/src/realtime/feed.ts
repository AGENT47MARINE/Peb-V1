/** The user's activity: the latest from before the app opened, and each event as it happens. */
import { create } from 'zustand';

import { api } from '../api/client';
import type { components } from '../api/schema';
import { unwrap } from '../onboarding/submit';
import { onActivity } from './events';

const KEPT = 100;

export type Activity = components['schemas']['ActivityItem'];

type Feed = {
  events: Activity[];
  /** Of the activity from before the app opened. */
  history: 'loading' | 'loaded' | 'failed';
};

const EMPTY: Feed = { events: [], history: 'loading' };
export const feedStore = create<Feed>(() => EMPTY);

let session = 0; // raised by each `startFeed`, so one user's history never reaches the next

/** Newest first. An event can come from the stream and in the history: ids tell. */
const merge = (events: Activity[], more: Activity[]) =>
  [...more.filter((next) => events.every((seen) => seen.id !== next.id)), ...events]
    .sort((a, b) => b.id - a.id)
    .slice(0, KEPT);

const failed = () =>
  feedStore.setState(({ history }) => (history === 'loaded' ? {} : { history: 'failed' }));

export async function loadHistory() {
  const mine = session;
  try {
    const rows = unwrap(await api.GET('/activity'));
    if (mine !== session) return;
    feedStore.setState(({ events }) => ({ events: merge(events, rows), history: 'loaded' }));
  } catch {
    if (mine === session) failed();
  }
}

/** Starts an empty feed. Returns a function that stops it. */
export function startFeed(): () => void {
  session += 1;
  feedStore.setState(EMPTY);
  return onActivity(
    ({ data }) => feedStore.setState(({ events }) => ({ events: merge(events, [data as Activity]) })),
    // Not before the stream is open: what happened in between would be in neither.
    { onReady: () => void loadHistory(), onLost: failed },
  );
}
