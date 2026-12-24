import createClient, { type Middleware } from 'openapi-fetch';
import { Alert } from 'react-native';

import { authStore } from '../auth/store';
import type { paths } from './schema';

export const API_URL = process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:8000';
if (__DEV__ && !process.env.EXPO_PUBLIC_API_URL) {
  // On a phone, localhost is the phone itself.
  console.warn(
    `EXPO_PUBLIC_API_URL is not set, so the app asks ${API_URL}. ` +
      'Set it in apps/mobile/.env, then run `npx expo start -c`.',
  );
}

const TIMEOUT_MS = 15_000;
/** A photo is large, and is screened before the reply. */
const UPLOAD_TIMEOUT_MS = 60_000;

/** `fetch` that gives up, so no screen waits for ever on a laptop that has gone quiet. */
async function timedFetch(request: Request) {
  const upload = request.method === 'POST' && request.url.endsWith('-photos');
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), upload ? UPLOAD_TIMEOUT_MS : TIMEOUT_MS);
  try {
    return await fetch(request, { signal: abort.signal }); // looked up per call, not at import
  } finally {
    clearTimeout(timer);
  }
}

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
  fetch: timedFetch,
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
