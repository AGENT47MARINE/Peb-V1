/** Activity with the real event stream under it: what the stream brings, and the history. */
import { act, fireEvent, renderRouter, screen } from 'expo-router/testing-library';

import { authStore } from '../auth/store';
import { feedStore } from '../realtime/feed';
import { requests, serve, useFakeServer } from './support/server';
import { shownText } from './support/shown';
import { lastStream, useFakeXhr } from './support/xhr';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));

useFakeServer();
useFakeXhr();
let user = 0;
beforeEach(() => {
  jest.useFakeTimers();
  authStore.getState().signIn(`feed-${++user}`);
  serve({ 'POST /me/heartbeat': [204] });
});
afterEach(() => jest.useRealTimers());

const tick = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));
const row = (id: number, kind: string) => ({ id, kind, payload: {}, created_at: 'x' });
const ready = (id: number) =>
  act(async () => lastStream().receive(`event: ready\ndata: {}\nid: ${id}\n\n`));
const event = (id: number, kind: string) =>
  act(async () => lastStream().receive(`id: ${id}\ndata: ${JSON.stringify(row(id, kind))}\n\n`));
const lines = () => screen.queryAllByTestId('activity').map((n) => n.props.accessibilityLabel);
const asked = () => requests().filter((r) => r === 'GET /activity').length;

async function open() {
  await renderRouter('./app', { initialUrl: '/activity' });
  await tick(1000);
}

test('the history joins what the stream brings: newest first, nothing twice', async () => {
  let reply = (_: [number, object]) => {};
  serve({ 'GET /activity': () => new Promise<[number, object]>((resolve) => (reply = resolve)) });
  await open();
  await ready(8);
  await event(9, 'message');
  await act(async () => reply([200, [row(9, 'message'), row(8, 'liked_you'), row(3, 'drop_ready')]]));
  expect(lines()).toEqual(['New message', 'Someone likes you', 'Your drop is ready']);
  await event(10, 'trailer_ready');
  expect(lines()[0]).toBe('Trailer ready');
  expect(lines()).toHaveLength(4);
  expect(shownText(screen.toJSON())).not.toMatch(/\d+\s?%/);
});

test('the history is asked for once the stream is ready, so nothing falls between', async () => {
  serve({ 'GET /activity': [200, []] });
  await open();
  expect(asked()).toBe(0);
  expect(screen.queryByText('Nothing yet.')).toBeNull(); // not known yet
  await ready(0);
  expect(asked()).toBe(1);
  expect(screen.getByText('Nothing yet.')).toBeTruthy();
});

test("one user's late history never reaches the next user", async () => {
  const replies: ((rows: object[]) => Promise<void>)[] = [];
  serve({
    'GET /activity': () =>
      new Promise<[number, object]>((resolve) => {
        replies.push((rows) => act(async () => resolve([200, rows])));
      }),
  });
  await open();
  await ready(8);
  expect(replies).toHaveLength(1);
  await act(async () => authStore.getState().signOut());
  await act(async () => authStore.getState().signIn(`feed-${++user}`));
  await tick(1000);
  await replies[0]([row(8, 'liked_you')]);
  expect(feedStore.getState()).toEqual({ events: [], history: 'loading' });
  await ready(20);
  await replies[1]([row(20, 'message')]);
  expect(feedStore.getState().events.map((e) => e.id)).toEqual([20]);
});

test("nor does one user's late failure", async () => {
  let answer = () => {};
  serve({
    'GET /activity': () =>
      new Promise<[number, object]>((resolve) => (answer = () => resolve([500, {}]))),
  });
  await open();
  await ready(8);
  await act(async () => authStore.getState().signOut());
  await act(async () => authStore.getState().signIn(`feed-${++user}`));
  await tick(1000);
  await act(async () => answer());
  expect(feedStore.getState().history).toBe('loading');
});

test('a history that cannot be loaded can be tried again', async () => {
  let down = true;
  serve({ 'GET /activity': () => (down ? [500, {}] : [200, [row(3, 'drop_ready')]]) });
  await open();
  await ready(3);
  expect(screen.queryByText('Nothing yet.')).toBeNull();
  down = false;
  await fireEvent.press(screen.getByText('Retry'));
  await tick(100);
  expect(lines()).toEqual(['Your drop is ready']);
  expect(screen.queryByText('Retry')).toBeNull();
});

test('a stream that cannot open says so rather than waiting', async () => {
  serve({ 'GET /activity': [200, []] });
  await open();
  await act(async () => lastStream().end(503));
  expect(screen.getByText("Can't load your activity")).toBeTruthy();
  await tick(8000); // the stream tries again by itself
  await ready(0);
  expect(screen.getByText('Nothing yet.')).toBeTruthy();
});
