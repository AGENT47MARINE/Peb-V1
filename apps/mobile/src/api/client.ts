import createClient, { type Middleware } from 'openapi-fetch';
import { Alert } from 'react-native';

import { authStore } from '../auth/store';
import type { paths } from './schema';

export const API_URL = process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:8000';

const bearer = () => `Bearer ${authStore.getState().token}`;

const session: Middleware = {
  onRequest({ request }) {
    if (authStore.getState().token) request.headers.set('Authorization', bearer());
    return request;
  },
  async onResponse({ request, response }) {
    // Only the current session: a slow reply to an old one must not sign out a new one.
    if (response.status === 401 && request.headers.get('Authorization') === bearer()) {
      authStore.getState().signOut();
    }
    if (response.status === 423) {
      const { retry_after_s } = await response.clone().json();
      Alert.alert(`Too many tries. Try again in ${Math.ceil(retry_after_s / 60)} min.`);
    }
  },
};

export const api = createClient<paths>({
  baseUrl: API_URL,
  fetch: (request) => fetch(request), // looked up per call, not captured at import
});
api.use(session);

/**
 * For routes the backend does not have yet, so they are not in schema.d.ts. Move each
 * caller to `api.GET`/`api.POST` once `npm run gen:api` lists its route.
 */
export function requestByPath<T>(method: 'get' | 'post' | 'delete', path: string, body?: object) {
  const request = api.request as unknown as (
    method: string,
    path: string,
    init?: object,
  ) => Promise<{ data?: T; error?: unknown; response: Response }>;
  return request(method, path, body && { body });
}

export async function callByPath(method: 'post' | 'delete', path: string): Promise<Response> {
  return (await requestByPath(method, path)).response;
}
