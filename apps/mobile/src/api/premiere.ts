/**
 * The premiere, as pebblin_api/routes/premiere.py sends it. These routes are not in
 * schema.d.ts yet: take the types from there once `npm run gen:api` lists them.
 */
import { unwrap } from '../onboarding/submit';
import type { Turn } from '../realtime/dateStream';
import { requestByPath } from './client';

export type ReactionKind = 'so_me' | 'not_me' | 'laugh' | 'love' | 'cringe';

export type Them = { first_name: string; is_synthetic: boolean };

export type Session = {
  id: number;
  mode: 'together' | 'solo';
  status: 'inviting' | 'playing' | 'lapsed' | 'done';
  started_at: string | null;
  server_now: string;
  n: number;
  line_seconds: number;
  you: 'a' | 'b';
  by: 'me' | 'them';
};

export type PremiereView = {
  status: 'generating' | 'ready';
  title: string;
  them: Them;
  eta_min: number | null;
  can_watch_together: boolean;
  note: string | null;
  session: Session | null;
};

export type Reaction = {
  id: number;
  turn_idx: number;
  kind: ReactionKind;
  by: 'me' | 'them';
  them: Them;
};

export type Recap = {
  moments: {
    turn_idx: number;
    speaker_name: string;
    text: string;
    /** Counted by kind. The app shows which kinds, never how many. */
    reactions: Partial<Record<ReactionKind, number>>;
  }[];
  ask_in_person: string | null;
};

const get = async <T>(path: string) => unwrap(await requestByPath<T>('get', path));
const post = async <T>(path: string, body?: object) =>
  unwrap(await requestByPath<T>('post', path, body));

export const getPremiere = (id: number) => get<PremiereView>(`/premieres/${id}`);
export const inviteTogether = (id: number) => post<Session>(`/premieres/${id}/together`);
export const joinSession = (sessionId: number) =>
  post<Session>(`/premieres/sessions/${sessionId}/join`);
/** Every line. It starts nothing on the server, so Watch together reads them here too. */
export const getLines = (id: number) =>
  post<{ turns: Turn[]; line_seconds: number }>(`/premieres/${id}/solo`);
export const getReactions = (id: number) => get<Reaction[]>(`/premieres/${id}/reactions`);
export const postReaction = (id: number, turn_idx: number, kind: ReactionKind) =>
  post<Reaction>(`/premieres/${id}/reactions`, { turn_idx, kind });
export const markFinished = (id: number) => post<Recap>(`/premieres/${id}/finished`);
export const getRecap = (id: number) => get<Recap>(`/premieres/${id}/recap`);
