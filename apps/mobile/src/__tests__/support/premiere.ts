/** A premiere's replies, as `/premieres` sends them. */
import { bodyOf, requests, serve } from './server';
import { turn } from './xhr';

export { bodyOf, requests, serve };

export const ravi = { first_name: 'Ravi', is_synthetic: false };
export const persona = { first_name: 'Kabir', is_synthetic: true };

export const session = (over: object = {}) => ({
  id: 5,
  mode: 'together',
  status: 'playing',
  started_at: new Date(Date.now()).toISOString(),
  server_now: new Date(Date.now()).toISOString(),
  n: 3,
  line_seconds: 3.5,
  you: 'a',
  by: 'me',
  ...over,
});

export const premiere = (over: object = {}) => ({
  status: 'ready',
  title: 'Planning a weekend trip',
  them: ravi,
  eta_min: null,
  can_watch_together: true,
  note: null,
  session: null,
  ...over,
});

export const turns = [
  turn(0, 'a', 'Mountains, obviously'),
  turn(1, 'b', 'Beaches or nothing'),
  turn(2, 'a', 'We could do both', true),
];

export const reaction = (id: number, turn_idx: number, kind: string, over: object = {}) => ({
  id,
  turn_idx,
  kind,
  by: 'them',
  them: ravi,
  ...over,
});

export const recap = {
  moments: [
    { turn_idx: 1, speaker_name: 'Ravi', text: 'Beaches or nothing', reactions: { love: 2 } },
  ],
  ask_in_person: 'Window or aisle?',
};
