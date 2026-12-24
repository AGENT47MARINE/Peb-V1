/** The drop, "Likes you", reports and blocks. */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';
import type { components } from './schema';

type Schemas = components['schemas'];

export type Person = Schemas['Person'];
export type Trailer = Schemas['TrailerView'];

/** A person and what liking them is called. Only a drop item, not a liker, has a date on. */
export type Card = Schemas['LikeCard'] & { agent_on_date?: boolean };

// Narrower than the schema, which cannot say that only a trailer item has a trailer.
export type DropItem = Omit<Schemas['DropItem'], 'kind' | 'trailer'> &
  ({ kind: 'trailer'; trailer: Trailer } | { kind: 'plain'; trailer: null });

export type Drop = Omit<Schemas['Drop'], 'items'> & { items: DropItem[] };

export type Action = Schemas['CardAction']['action'];
/** `recap` names a premiere by its date id. */
export type ReportKind = Schemas['NewReport']['target_kind'];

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
