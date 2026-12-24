/**
 * Chats, unmatch and block, as pebblin_api/routes/chats.py sends them. These routes are not
 * in schema.d.ts yet: take the types from there once `npm run gen:api` lists them.
 */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';

export const MAX_BODY = 1000;

export type Other = {
  id: number;
  first_name: string | null;
  is_synthetic: boolean;
  avatar_seed: string | null;
  photo_url: string | null;
};

export type Message = { id: number; sender: 'me' | 'them'; body: string; is_ai: boolean };

export type ChatSummary = {
  chat_id: number;
  other: Other;
  last_message: Message | null;
  premiere: {
    date_id: number;
    status: 'generating' | 'ready' | 'unavailable';
    title: string;
  } | null;
};

export type ChatView = {
  icebreaker: string | null;
  /** The trailer the icebreaker came from, which a report names. */
  trailer_id: number | null;
  status: 'open' | 'closed';
  other: Other;
  is_practice: boolean;
};

const get = async <T>(path: string) => unwrap(await requestByPath<T>('get', path));
const post = async <T>(path: string, body?: object) =>
  unwrap(await requestByPath<T>('post', path, body));

export const getChats = () => get<ChatSummary[]>('/chats');
export const getChat = (id: number) => get<ChatView>(`/chats/${id}`);
export const getMessages = (id: number, after: number) =>
  get<Message[]>(`/chats/${id}/messages?after_id=${after}`);
export const postMessage = (id: number, body: string) => post(`/chats/${id}/messages`, { body });
export const unmatch = (id: number) => post(`/chats/${id}/unmatch`);
export const block = (userId: number) => post(`/users/${userId}/block`);
