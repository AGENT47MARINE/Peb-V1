import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { api } from '../api/client';
import { authStore } from '../auth/store';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));

const fetchMock = jest.fn<Promise<Response>, [Request]>();
const realFetch = global.fetch;

function respond(status: number, body: unknown = {}) {
  fetchMock.mockImplementation(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
}

const sent = () => fetchMock.mock.calls[fetchMock.mock.calls.length - 1][0];

beforeAll(() => {
  global.fetch = fetchMock as unknown as typeof fetch;
});
afterAll(() => {
  global.fetch = realFetch;
});
beforeEach(() => {
  jest.clearAllMocks();
  authStore.getState().signOut();
});

test('bearer + 401 signs out', async () => {
  authStore.getState().signIn('t1');
  respond(200);
  await api.GET('/me');
  expect(sent().url).toBe('http://localhost:8000/me');
  expect(sent().headers.get('Authorization')).toBe('Bearer t1');
  expect(authStore.getState().token).toBe('t1');

  respond(401, { detail: 'Sign in again' });
  await api.GET('/me');
  expect(authStore.getState().token).toBeNull();
});

test('a late 401 for an old token keeps the new session', async () => {
  authStore.getState().signIn('old');
  fetchMock.mockImplementation(async () => {
    authStore.getState().signIn('new');
    return new Response('{}', { status: 401 });
  });
  await api.GET('/me');
  expect(authStore.getState().token).toBe('new');
});

test('no Authorization header when signed out', async () => {
  respond(200);
  await api.GET('/me');
  expect(sent().headers.get('Authorization')).toBeNull();
});

test('423 says how many minutes to wait', async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  respond(423, { retry_after_s: 841 });
  const { error } = await api.POST('/auth/login', { body: { username: 'asha', pin: '1234' } });
  expect(alert).toHaveBeenCalledWith('Too many tries. Try again in 15 min.');
  expect(error).toEqual({ retry_after_s: 841 }); // the caller can still read the body
});

test('the token is kept in secure storage', async () => {
  authStore.getState().signIn('t1');
  await Promise.resolve();
  expect(SecureStore.setItemAsync).toHaveBeenLastCalledWith(
    'pebblin-auth',
    expect.stringContaining('"token":"t1"'),
  );
});

test('unreadable secure storage still finishes loading, signed out', async () => {
  const finished = jest.fn();
  const unsubscribe = authStore.persist.onFinishHydration(finished);
  jest.mocked(SecureStore.getItemAsync).mockRejectedValueOnce(new Error('keystore'));
  await authStore.persist.rehydrate();
  expect(finished).toHaveBeenCalled(); // otherwise the app stays blank
  expect(authStore.getState().token).toBeNull();
  unsubscribe();
});

/** A server that never answers, and lets go only when the request is aborted. */
function hang() {
  const signals: AbortSignal[] = [];
  fetchMock.mockImplementation(
    ((_request: Request, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        signals.push(init!.signal!);
        init!.signal!.addEventListener('abort', () => reject(new Error('aborted')));
      })) as (request: Request) => Promise<Response>,
  );
  return signals;
}

test('a request that gets no answer is given up after 15 s', async () => {
  jest.useFakeTimers();
  const signals = hang();
  const failed = expect(api.GET('/me')).rejects.toThrow('aborted');
  await jest.advanceTimersByTimeAsync(14_000);
  expect(signals[0].aborted).toBe(false);
  await jest.advanceTimersByTimeAsync(2_000);
  await failed;
  jest.useRealTimers();
});

test('a photo upload is given longer', async () => {
  jest.useFakeTimers();
  const signals = hang();
  const failed = expect(
    api.POST('/me/profile-photos', { body: { file: '' }, bodySerializer: () => new FormData() }),
  ).rejects.toThrow('aborted');
  await jest.advanceTimersByTimeAsync(59_000);
  expect(signals[0].aborted).toBe(false);
  await jest.advanceTimersByTimeAsync(2_000);
  await failed;
  jest.useRealTimers();
});

test.each([
  [undefined, 1],
  ['http://192.168.1.2:8000', 0],
])('with EXPO_PUBLIC_API_URL %s, development warns %i time(s)', (url, times) => {
  const before = process.env.EXPO_PUBLIC_API_URL;
  if (url) process.env.EXPO_PUBLIC_API_URL = url;
  else delete process.env.EXPO_PUBLIC_API_URL;
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  jest.isolateModules(() => require('../api/client'));
  expect(warn.mock.calls.filter(([m]) => String(m).includes('EXPO_PUBLIC_API_URL'))).toHaveLength(
    times,
  );
  warn.mockRestore();
  if (before === undefined) delete process.env.EXPO_PUBLIC_API_URL;
  else process.env.EXPO_PUBLIC_API_URL = before;
});
