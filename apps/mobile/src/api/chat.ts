/** Chats, unmatch and block. */
import { unwrap } from '../onboarding/submit';
import { requestByPath } from './client';
import type { components } from './schema';

type Schemas = components['schemas'];

export const MAX_BODY = 1000;

export type Other = Schemas['Other'];
export type Message = Schemas['MessageView'];
export type ChatSummary = Schemas['ChatSummary'];
export type ChatView = Schemas['ChatView'];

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
