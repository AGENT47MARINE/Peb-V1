/** The premiere: its card, Watch together, reactions and recap. */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';
import type { components } from './schema';

type Schemas = components['schemas'];

export type ReactionKind = Schemas['NewReaction']['kind'];
export type Them = Schemas['Them'];
export type Session = Schemas['SessionView'];
export type PremiereView = Schemas['PremiereView'];
export type Reaction = Schemas['ReactionView'];

type Moment = Omit<Schemas['Moment'], 'reactions'> & {
  // Narrower than the schema's `{ [key: string]: number }`, so that each kind has its label.
  // Counted by kind. The app shows which kinds, never how many.
  reactions: Partial<Record<ReactionKind, number>>;
};
export type Recap = Omit<Schemas['RecapView'], 'moments'> & { moments: Moment[] };

const get = async <T>(path: string) => unwrap(await requestByPath<T>('get', path));
const post = async <T>(path: string, body?: object) =>
  unwrap(await requestByPath<T>('post', path, body));

export const getPremiere = (id: number) => get<PremiereView>(`/premieres/${id}`);
export const inviteTogether = (id: number) => post<Session>(`/premieres/${id}/together`);
export const joinSession = (sessionId: number) =>
  post<Session>(`/premieres/sessions/${sessionId}/join`);
/** Every line. It starts nothing on the server, so Watch together reads them here too. */
export const getLines = (id: number) =>
  post<Schemas['SoloView']>(`/premieres/${id}/solo`);
export const getReactions = (id: number) => get<Reaction[]>(`/premieres/${id}/reactions`);
export const postReaction = (id: number, turn_idx: number, kind: ReactionKind) =>
  post<Reaction>(`/premieres/${id}/reactions`, { turn_idx, kind });
export const markFinished = (id: number) => post<Recap>(`/premieres/${id}/finished`);
export const getRecap = (id: number) => get<Recap>(`/premieres/${id}/recap`);
