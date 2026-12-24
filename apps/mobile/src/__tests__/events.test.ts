import { AppState, type AppStateStatus } from 'react-native';

import { api } from '../api/client';
import { authStore } from '../auth/store';
import { onActivity, startRealtime } from '../realtime/events';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));

/** Stands in for the network under the real react-native-sse. */
class FakeXHR {
  static LOADING = 3;
  static DONE = 4;
  static all: FakeXHR[] = [];
  url = '';
  headers: Record<string, string> = {};
  readyState = 0;
  status = 0;
  responseText = '';
  aborted = false;
  onreadystatechange?: () => void;
  onerror?: () => void;
  constructor() {
    FakeXHR.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    // Like a real XHR, a repeated header is appended, not replaced.
    this.headers[name] = name in this.headers ? `${this.headers[name]}, ${value}` : value;
  }
  send() {}
  abort() {
    this.aborted = true;
  }
  receive(chunk: string) {
    this.status = 200;
    this.readyState = 3;
    this.responseText += chunk;
    this.onreadystatechange?.();
  }
  end(status = 200) {
    this.status = status;
    this.readyState = 4;
    this.onreadystatechange?.();
  }
  drop() {
    this.status = 0;
    this.readyState = 4;
    this.onreadystatechange?.();
    this.onerror?.();
  }
}

const realXHR = global.XMLHttpRequest;
let appState: (state: AppStateStatus) => void;
let stop: (() => void) | undefined;
let token = 0;
const removeAppState = jest.fn();
let post: jest.SpyInstance;

const live = () => FakeXHR.all.filter((x) => !x.aborted && x.readyState !== 4);
const last = () => FakeXHR.all[FakeXHR.all.length - 1];

beforeAll(() => {
  global.XMLHttpRequest = FakeXHR as unknown as typeof XMLHttpRequest;
});
afterAll(() => {
  global.XMLHttpRequest = realXHR;
});
beforeEach(() => {
  jest.useFakeTimers();
  FakeXHR.all = [];
  authStore.getState().signIn(`t${++token}`);
  jest.spyOn(AppState, 'addEventListener').mockImplementation((_type, listener) => {
    appState = listener as typeof appState;
    return { remove: removeAppState };
  });
  post = jest.spyOn(api, 'POST').mockResolvedValue({} as never);
});
afterEach(() => {
  stop?.();
  stop = undefined;
  jest.restoreAllMocks();
  jest.clearAllMocks();
  jest.useRealTimers();
});

function start() {
  stop = startRealtime();
  jest.advanceTimersByTime(1000); // react-native-sse connects after a short delay
}

test('realtime closes on background and resumes with Last-Event-ID', () => {
  const seen: unknown[] = [];
  const unsubscribe = onActivity((e) => seen.push(e));
  start();
  expect(live()).toHaveLength(1);
  expect(last().url).toBe('http://localhost:8000/events');
  expect(last().headers.Authorization).toBe(`Bearer t${token}`);
  expect(last().headers['Last-Event-ID']).toBeUndefined();

  last().receive('id: 7\ndata: {"kind":"drop"}\n\n');
  expect(seen).toEqual([{ id: '7', data: { kind: 'drop' } }]);

  appState('background');
  expect(live()).toHaveLength(0);
  jest.advanceTimersByTime(60_000);
  expect(FakeXHR.all).toHaveLength(1);

  appState('active');
  jest.advanceTimersByTime(1000);
  expect(live()).toHaveLength(1);
  expect(last().headers['Last-Event-ID']).toBe('7');
  unsubscribe();
});

test('a repeated "active" keeps one connection', () => {
  start();
  appState('inactive');
  appState('active');
  jest.advanceTimersByTime(1000);
  expect(FakeXHR.all).toHaveLength(1);
});

test.each([
  ['the network drops', (x: FakeXHR) => x.drop()],
  ['the server answers with an error', (x: FakeXHR) => x.end(503)],
  ['the server ends the stream', (x: FakeXHR) => x.end()],
])('reconnects once when %s', (_name, fail) => {
  start();
  last().receive('id: 3\ndata: {}\n\n');
  fail(last());
  jest.advanceTimersByTime(8_000);
  expect(FakeXHR.all).toHaveLength(2);
  expect(last().headers['Last-Event-ID']).toBe('3');
});

const READY = 'event: ready\ndata: {}\nid: 41\n\n';

test.each([
  ['a dropped stream', () => last().drop()],
  ['the background', () => [appState('background'), appState('active')]],
])('after %s with only `ready` heard, it resumes from there', (_name, interrupt) => {
  const seen: unknown[] = [];
  const ready = jest.fn();
  const unsubscribe = onActivity((e) => seen.push(e), { onReady: ready });
  start();
  last().receive(READY);
  expect(ready).toHaveBeenCalledTimes(1);
  interrupt();
  jest.advanceTimersByTime(8_000);
  expect(FakeXHR.all).toHaveLength(2);
  expect(last().headers['Last-Event-ID']).toBe('41');
  expect(seen).toEqual([]);
  unsubscribe();
});

test('`ready` is a sign of life', () => {
  start();
  jest.advanceTimersByTime(30_000);
  last().receive(READY);
  jest.advanceTimersByTime(30_000);
  expect(FakeXHR.all).toHaveLength(1);
});

test('a 401 on the stream signs out and does not reconnect', () => {
  start();
  last().end(401);
  expect(authStore.getState().token).toBeNull();
  jest.advanceTimersByTime(60_000);
  expect(FakeXHR.all).toHaveLength(1);
});

test('a different session does not inherit Last-Event-ID', () => {
  start();
  last().receive('id: 9\ndata: {}\n\n');
  stop!();
  authStore.getState().signIn('someone-else');
  start();
  expect(last().headers['Last-Event-ID']).toBeUndefined();
});

test('heartbeat every 30s', () => {
  start(); // one beat on connecting, then one per 30 s
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenLastCalledWith('/me/heartbeat');
  jest.advanceTimersByTime(29_000);
  expect(post).toHaveBeenCalledTimes(2);
  jest.advanceTimersByTime(30_000);
  expect(post).toHaveBeenCalledTimes(3);

  appState('background');
  jest.advanceTimersByTime(90_000);
  expect(post).toHaveBeenCalledTimes(3);
});

test('stop closes the stream and stops listening', () => {
  start();
  stop!();
  stop = undefined;
  expect(live()).toHaveLength(0);
  expect(removeAppState).toHaveBeenCalled();
  jest.advanceTimersByTime(90_000);
  expect(post).toHaveBeenCalledTimes(1);
  expect(FakeXHR.all).toHaveLength(1);
});

const PING = 'event: ping\ndata: {}\n\n';

test('pings keep the stream, and are not activity or a new event id', () => {
  const seen: unknown[] = [];
  const unsubscribe = onActivity((e) => seen.push(e));
  start();
  last().receive('id: 7\ndata: {"kind":"drop"}\n\n');
  for (let i = 0; i < 8; i++) {
    jest.advanceTimersByTime(15_000);
    last().receive(PING);
  }
  expect(FakeXHR.all).toHaveLength(1);
  expect(seen).toHaveLength(1);
  unsubscribe();
});

test('40 s of silence reconnects with the last real event id', () => {
  start();
  last().receive(`id: 7\ndata: {}\n\n${PING}`);
  jest.advanceTimersByTime(39_000);
  expect(FakeXHR.all).toHaveLength(1);
  jest.advanceTimersByTime(2_000);
  expect(FakeXHR.all).toHaveLength(2);
  expect(live()).toHaveLength(1);
  expect(last().headers['Last-Event-ID']).toBe('7');
  jest.advanceTimersByTime(41_000); // a connection that never answers is given up too
  expect(FakeXHR.all).toHaveLength(3);
  expect(live()).toHaveLength(1);
});

test('no watchdog reconnect in the background or after stop', () => {
  start();
  appState('background');
  jest.advanceTimersByTime(120_000);
  expect(FakeXHR.all).toHaveLength(1);
  appState('active');
  stop!();
  stop = undefined;
  jest.advanceTimersByTime(120_000);
  expect(live()).toHaveLength(0);
});

test('a garbled event is ignored and the stream goes on', () => {
  const seen: unknown[] = [];
  const unsubscribe = onActivity((e) => seen.push(e));
  start();
  expect(() => last().receive('id: 1\ndata: {"kind"\n\nid: 2\ndata: null\n\n')).not.toThrow();
  last().receive('id: 3\ndata: {}\n\n');
  expect(seen).toEqual([{ id: '3', data: {} }]);
  unsubscribe();
});
