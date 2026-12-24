/**
 * The drop, "Likes you", reports and blocks, as routes/drops.py and routes/reports.py give
 * them. Not in schema.d.ts yet: take the types from there once `npm run gen:api` lists them.
 */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';

export type Person = {
  user_id: number;
  first_name: string | null;
  age: number | null;
  distance_band: string | null;
  is_synthetic: boolean;
  avatar_seed: string | null;
  photo_url: string | null;
  prompts: { question: string; answer: string }[];
  interests: string[];
};

/** `TrailerView` in pebblin_core/dates/trailers.py. */
export type Trailer = {
  trailer_id: number;
  date_id: number;
  best_lines: { speaker_name: string; text: string }[];
  why_click: string;
  worth_knowing: string | null;
  icebreaker: string;
  label: string;
};

/** A person and what liking them is called: all that "Likes you" sends. */
export type Card = { person: Person; like_label: string; agent_on_date?: boolean };

export type DropItem = Card & {
  item_id: number;
  /** A trailer card for someone the user sent their agent to. */
  trailer_ready: boolean;
  /** Liked, and the agents are on a date: a trailer is coming. */
  agent_on_date: boolean;
} & ({ kind: 'trailer'; trailer: Trailer } | { kind: 'plain'; trailer: null });

export type Drop = {
  items: DropItem[];
  empty_reason: string | null;
  preparing_eta_min: number | null;
};

export type Action = 'like' | 'interested' | 'pass';
/** `recap` names a premiere by its date id. */
export type ReportKind = 'user' | 'trailer' | 'turn' | 'message' | 'persona_reply' | 'recap';

export const getDrop = async () => unwrap(await requestByPath<Drop>('get', '/drop'));

export const getLikes = async () =>
  unwrap(await requestByPath<{ items: Card[] }>('get', '/likes-you')).items;

export const actOnItem = async (itemId: number, action: Action) =>
  unwrap(await requestByPath('post', `/drop/${itemId}`, { action }));

/** On someone from "Likes you", who has no drop item. */
export const actOnLiker = async (userId: number, action: Action) =>
  unwrap(await requestByPath('post', `/likes-you/${userId}`, { action }));

export const sendReport = async (target_kind: ReportKind, target_id: number, reason: string) =>
  unwrap(await requestByPath('post', '/reports', { target_kind, target_id, reason }));

export const blockUser = async (userId: number) =>
  unwrap(await requestByPath('post', `/users/${userId}/block`));
