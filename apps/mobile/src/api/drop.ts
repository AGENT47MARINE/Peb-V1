/**
 * The drop, "Likes you" and reports, as the plan's interface gives them. These routes are
 * not in schema.d.ts yet: take the types from there once `npm run gen:api` lists them.
 */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';

export type Person = {
  user_id: number;
  first_name: string;
  age: number;
  distance_band: string;
  is_synthetic: boolean;
  avatar_seed?: string | null;
  photo_url?: string | null;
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

export type Card = { person: Person; like_label: string; item_id?: number | null };

export type DropItem = Card & { item_id: number } & (
    | { kind: 'trailer'; trailer: Trailer }
    | { kind: 'plain'; trailer: null }
  );

export type Drop = {
  items: DropItem[];
  empty_reason: string | null;
  preparing_eta_min: number | null;
};

export type Action = 'like' | 'interested' | 'pass';
export type ReportKind = 'trailer' | 'turn' | 'persona_reply' | 'user';

export const getDrop = async () => unwrap(await requestByPath<Drop>('get', '/drop'));

export const getLikes = async () => unwrap(await requestByPath<Card[]>('get', '/likes-you'));

export const actOnItem = async (itemId: number, action: Action) =>
  unwrap(await requestByPath('post', `/drop/${itemId}`, { action }));

export const sendReport = async (target_kind: ReportKind, target_id: number, reason: string) =>
  unwrap(await requestByPath('post', '/reports', { target_kind, target_id, reason }));
