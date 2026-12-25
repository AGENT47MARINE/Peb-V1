import { act, fireEvent, renderRouter, screen, waitFor, within } from 'expo-router/testing-library';
import { Alert, AppState, type AppStateStatus } from 'react-native';

import { authStore } from '../auth/store';
import {
  bodyOf,
  persona,
  premiere,
  reaction,
  recap,
  requests,
  serve,
  session,
  turns,
} from './support/premiere';
import { useFakeServer } from './support/server';
import { shownText } from './support/shown';
import { lastStream, liveStreams, useFakeXhr } from './support/xhr';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));
const mockActivity = new Set<(event: { id: string; data: unknown }) => void>();
jest.mock('../realtime/events', () => ({
  startRealtime: jest.fn(() => jest.fn()),
  onActivity: jest.fn((listener) => {
    mockActivity.add(listener);
    return () => mockActivity.delete(listener);
  }),
}));

useFakeServer();
useFakeXhr();

let appState: ((state: AppStateStatus) => void)[] = [];
beforeEach(() => {
  mockActivity.clear();
  appState = [];
  jest.spyOn(AppState, 'addEventListener').mockImplementation((_type, listener) => {
    appState.push(listener as (state: AppStateStatus) => void);
    return { remove: () => void (appState = appState.filter((l) => l !== listener)) };
  });
  authStore.getState().signIn('t1');
});
afterEach(() => jest.restoreAllMocks());

const start = (url = '/premiere/90') => renderRouter('./app', { initialUrl: url });
/** In steps, so that effects run between one timer and the next, as on a phone. */
const wait = async (ms: number) => {
  for (let done = 0; done < ms; done += 500) await act(() => jest.advanceTimersByTimeAsync(500));
};
const press = (text: string) => fireEvent.press(screen.getByText(text));
const count = (key: string) => requests().filter((r) => r === key).length;
const line = (idx: number) => within(screen.getByTestId(`line-${idx}`));
const noPercentages = () => {
  const text = shownText(screen.toJSON());
  expect(text).toContain('weekend trip'); // the scan did reach the screen
  expect(text).not.toMatch(/\d+\s?%/);
};
const stream = (data: object, id?: number) =>
  act(async () =>
    lastStream().receive(`${id ? `id: ${id}\n` : ''}data: ${JSON.stringify(data)}\n\n`),
  );

/** A ready premiere with its lines and no reactions. */
function ready(view: () => object = () => premiere(), more: Parameters<typeof serve>[0] = {}) {
  serve({
    'GET /premieres/90': () => [200, view()],
    'POST /premieres/90/solo': [200, { turns, line_seconds: 3.5 }],
    'GET /premieres/90/reactions': [200, []],
    'POST /premieres/90/finished': [200, recap],
    'GET /premieres/90/recap': [200, recap],
    ...more,
  });
}

test('a premiere still being made says how long', async () => {
  serve({
    'GET /premieres/90': [200, premiere({ status: 'generating', eta_min: 4 })],
  });
  await start();
  expect(
    await screen.findByText('Your agents are still on their date, about 4 min'),
  ).toBeTruthy();
  expect(screen.queryByText('Watch on your own')).toBeNull();
});

test('a chat that cannot watch together offers only solo, with the note', async () => {
  ready(() =>
    premiere({ can_watch_together: false, note: "Watch together isn't available for this chat" }),
  );
  await start();
  expect(await screen.findByText("Watch together isn't available for this chat")).toBeTruthy();
  expect(screen.getByText('Watch on your own')).toBeTruthy();
  expect(screen.queryByText('Watch together')).toBeNull();
});

test('so me / not me only on own lines', async () => {
  ready(undefined, {
    'POST /premieres/90/reactions': [201, reaction(1, 0, 'so_me', { by: 'me' })],
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(12_000);

  await fireEvent.press(line(0).getByText('Mountains, obviously'));
  for (const label of ['So me', 'Not me', '😂', '🥰', '😬']) {
    expect(line(0).getByText(label)).toBeTruthy();
  }
  await fireEvent.press(line(1).getByText('Beaches or nothing'));
  expect(line(1).getByText('😂')).toBeTruthy();
  expect(line(1).queryByText('So me')).toBeNull();
  expect(line(1).queryByText('Not me')).toBeNull();

  expect(line(0).queryByText('So me')).toBeNull(); // one line's buttons at a time
  await fireEvent.press(line(0).getByText('Mountains, obviously'));
  await fireEvent.press(line(0).getByText('So me'));
  await expect(bodyOf('POST /premieres/90/reactions')).resolves.toEqual({
    turn_idx: 0,
    kind: 'so_me',
  });
  expect(await line(0).findByText('You: So me')).toBeTruthy();
});

test('solo: paced on the phone, reactions wait for their line, then the recap', async () => {
  ready(() => premiere({ them: persona }), {
    'GET /premieres/90/reactions': [
      200,
      [reaction(1, 2, 'love', { them: persona }), reaction(2, 0, 'so_me', { them: persona })],
    ],
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(2_000);
  expect(line(0).getByText('Kabir: So me')).toBeTruthy();
  expect(screen.queryByText('Kabir: 🥰')).toBeNull(); // line 2 has not played
  expect(screen.queryByText('Window or aisle?')).toBeNull();

  await wait(10_000);
  expect(line(2).getByText('Kabir: 🥰')).toBeTruthy();
  expect(line(2).getByText('not confirmed: ask them')).toBeTruthy();
  expect(await screen.findByText('Window or aisle?')).toBeTruthy();
  expect(count('POST /premieres/90/finished')).toBe(1);
  // The persona is badged on the header, their lines, their reactions and the recap.
  expect(line(1).getAllByText('AI persona').length).toBeGreaterThan(0);
  expect(line(2).getByText('AI persona')).toBeTruthy(); // on the reaction: the line is yours
  const card = within(screen.getByTestId('recap'));
  expect(card.getByText('AI persona')).toBeTruthy();
  expect(card.getByText('🥰')).toBeTruthy(); // which reactions, never how many
  expect(card.getAllByText('Report this AI message')).toHaveLength(2); // a moment, the question
  expect(screen.getAllByText('Report this AI message')).toHaveLength(5); // 3 lines, moment, question
  expect(shownText(screen.toJSON())).not.toMatch(/🥰 ?\d/);
  noPercentages();
});

test('lapse copy', async () => {
  let current: object | null = null;
  ready(() => premiere({ session: current }), {
    'POST /premieres/90/together': () => {
      current = session({ status: 'inviting', started_at: null });
      return [200, current];
    },
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch together'));
  expect(await screen.findByText('Waiting for them to join')).toBeTruthy();
  await wait(1_000);
  expect(lastStream().url).toBe('http://localhost:8000/premieres/90/stream?after=0');
  expect(lastStream().headers.Authorization).toBe('Bearer t1');

  current = session({ status: 'lapsed', started_at: null });
  await stream({ type: 'session', session: current, lapsed: true });
  expect(screen.getByText("They're not here right now")).toBeTruthy();
  expect(screen.getByText('Watch on your own')).toBeTruthy();
  expect(screen.getByText('Try again later')).toBeTruthy();
  noPercentages();

  await press('Watch on your own');
  await wait(2_000);
  expect(screen.getByText('Mountains, obviously')).toBeTruthy();
  expect(screen.queryByText("They're not here right now")).toBeNull();
});

test('the invited one joins, and both phones follow the server', async () => {
  const invite = session({ status: 'inviting', started_at: null, by: 'them' });
  let current: object = invite;
  // As the server does, each reply carries its clock's time.
  ready(() => premiere({ session: { ...current, server_now: new Date().toISOString() } }), {
    'POST /premieres/sessions/5/join': () => {
      current = session({ by: 'them' });
      return [200, current];
    },
  });
  await start();
  await fireEvent.press(await screen.findByText('Join'));
  expect(await screen.findByText('Mountains, obviously')).toBeTruthy();
  expect(screen.queryByText('Beaches or nothing')).toBeNull();
  expect(screen.getByTestId('typing')).toBeTruthy();
  await wait(1_000);

  await stream({ type: 'reaction', ...reaction(3, 1, 'laugh') }, 3);
  expect(screen.queryByText('Ravi: 😂')).toBeNull(); // not before its line
  await wait(3_000);
  expect(screen.getByText('Beaches or nothing')).toBeTruthy();
  expect(line(1).getByText('Ravi: 😂')).toBeTruthy();
  await stream({ type: 'reaction', ...reaction(4, 0, 'love') }, 4);
  expect(line(0).getByText('Ravi: 🥰')).toBeTruthy();

  await wait(8_000);
  expect(await screen.findByText('Window or aisle?')).toBeTruthy();
  expect(screen.queryByTestId('typing')).toBeNull();
  noPercentages();
});

const asked = (text: string) => ({ ...recap, ask_in_person: text });

test('a recap that changes shows on the other phone, once this one has finished', async () => {
  let current = asked('Window or aisle?');
  let saved = false;
  const playing = session();
  ready(() => premiere({ session: { ...playing, server_now: new Date().toISOString() } }), {
    'POST /premieres/90/finished': () => (saved ? [200, current] : [500, {}]),
    'GET /premieres/90/recap': () => [200, current],
  });
  await start();
  await screen.findByText('Mountains, obviously');
  await wait(1_000);
  await stream({ type: 'recap' }); // the other one finished first
  await wait(1_000);
  expect(count('GET /premieres/90/recap')).toBe(0);
  expect(screen.queryByTestId('recap')).toBeNull();

  await wait(10_000); // the end, but the server could not save it
  expect(count('POST /premieres/90/finished')).toBeGreaterThan(0);
  await stream({ type: 'recap' });
  expect(count('GET /premieres/90/recap')).toBe(0);
  expect(screen.queryByTestId('recap')).toBeNull();
  saved = true;
  await wait(6_000);
  expect(screen.getByText('Window or aisle?')).toBeTruthy();

  current = asked('Tea or coffee?');
  await stream({ type: 'recap' });
  await wait(500);
  expect(screen.getByText('Tea or coffee?')).toBeTruthy();

  // One made after the session's end is not announced: `done` is the last cue.
  current = asked('Hills or sea?');
  await act(async () =>
    lastStream().receive('event: done\ndata: {"you":"a","status":"done"}\n\n'),
  );
  await wait(500);
  expect(screen.getByText('Hills or sea?')).toBeTruthy();
});

test('an older recap that arrives late does not replace a newer one', async () => {
  const playing = session();
  const replies: ((text: string) => Promise<void>)[] = [];
  ready(() => premiere({ session: { ...playing, server_now: new Date().toISOString() } }), {
    'GET /premieres/90/recap': () =>
      new Promise<[number, object]>((resolve) => {
        replies.push((text) => act(async () => resolve([200, asked(text)])));
      }),
  });
  await start();
  await screen.findByText('Mountains, obviously');
  await wait(11_000);
  expect(screen.getByTestId('recap')).toBeTruthy();
  replies.length = 0;
  for (let cue = 0; cue < 3; cue++) await stream({ type: 'recap' });
  expect(replies).toHaveLength(3);
  await replies[0]('The first'); // in order, each is shown
  expect(screen.getByText('The first')).toBeTruthy();
  await replies[2]('The third');
  await replies[1]('The second');
  await wait(500);
  expect(screen.getByText('The third')).toBeTruthy();
  expect(screen.queryByText('The second')).toBeNull();
});

test('the end of the session is a cue too, though its frame closes the stream', async () => {
  let current = asked('Window or aisle?');
  const playing = session();
  ready(() => premiere({ session: { ...playing, server_now: new Date().toISOString() } }), {
    'GET /premieres/90/recap': () => [200, current],
  });
  await start();
  await screen.findByText('Mountains, obviously');
  await wait(11_000);
  expect(screen.getByText('Window or aisle?')).toBeTruthy();
  current = asked('Tea or coffee?');
  await stream({ type: 'session', session: { ...playing, status: 'done' } });
  await wait(500);
  expect(screen.getByText('Tea or coffee?')).toBeTruthy();
});

test('back from the background, it rejoins at the server line with nothing twice', async () => {
  const startedAt = new Date(Date.now()).toISOString();
  let behind = 0;
  ready(() =>
    premiere({
      session: session({
        n: 3,
        started_at: startedAt,
        server_now: new Date(Date.now() + behind).toISOString(),
      }),
    }),
  );
  await start();
  await screen.findByText('Mountains, obviously');
  await wait(1_000);
  await stream({ type: 'reaction', ...reaction(3, 0, 'love') }, 3);

  await act(async () => appState.forEach((l) => l('background')));
  expect(liveStreams()).toHaveLength(0);
  behind = 6_000; // the server is two lines on
  await act(async () => appState.forEach((l) => l('active')));
  await wait(500);
  expect(screen.getByText('We could do both')).toBeTruthy();
  for (const text of ['Mountains, obviously', 'Beaches or nothing', 'We could do both']) {
    expect(screen.getAllByText(text)).toHaveLength(1);
  }
  // It asks only for the reactions it has not seen.
  expect(lastStream().url).toBe('http://localhost:8000/premieres/90/stream?after=3');
});

test.each([
  ['its own words', [409, { detail: 'Not now' }], 'Not now'],
  ['no words', [500, {}], 'Something went wrong. Try again.'],
  ['nothing at all', null, "Can't reach the server"],
])('a load that fails with %s', async (_name, reply, text) => {
  const fail = () => {
    if (!reply) throw new TypeError('Network request failed');
    return reply as [number, object];
  };
  serve({ 'GET /premieres/90': fail });
  await start();
  expect(await screen.findByText(text as string)).toBeTruthy();
});

test('a premiere that is gone says so and stops asking', async () => {
  serve({ 'GET /premieres/90': [410, { detail: 'This premiere is no longer available' }] });
  await start();
  expect(await screen.findByText('This premiere is no longer available')).toBeTruthy();
  await wait(60_000);
  expect(count('GET /premieres/90')).toBe(1);
  expect(screen.queryByText('Watch on your own')).toBeNull();
  expect(screen.getByText('Back to chats')).toBeTruthy();
});

test('a stream that closes because the chat ended leads to the gone state', async () => {
  let gone = false;
  serve({
    'GET /premieres/90': () =>
      gone ? [410, {}] : [200, premiere({ session: session({ status: 'inviting' }) })],
  });
  await start();
  await screen.findByText('Waiting for them to join');
  await wait(1_000);
  gone = true;
  await act(async () =>
    lastStream().receive('event: done\ndata: {"you":"a","status":"closed"}\n\n'),
  );
  expect(await screen.findByText('This premiere is no longer available')).toBeTruthy();
});

test('an invite to watch prompts, only while it still stands', async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  let current: object = session({ status: 'lapsed', by: 'them' });
  serve({
    'GET /premieres/90': () => [200, premiere({ session: current })],
    'GET /drop': [200, { items: [], empty_reason: 'Nothing', preparing_eta_min: null }],
  });
  await start('/drop');
  const invite = (id: number) =>
    act(async () => {
      mockActivity.forEach((l) =>
        l({ id: String(id), data: { id, kind: 'watch_invite', payload: { date_id: 90 } } }),
      );
      await jest.advanceTimersByTimeAsync(100);
    });
  await invite(1);
  expect(alert).not.toHaveBeenCalled();

  current = session({ status: 'inviting', started_at: null, by: 'them' });
  await invite(2);
  expect(alert.mock.calls[0][0]).toBe("You're invited to watch together");
  await act(async () => alert.mock.calls[0][2]?.find((b) => b.text === 'Open')?.onPress?.());
  await waitFor(() => expect(screen).toHavePathname('/premiere/90'));
  expect(await screen.findByText('Join')).toBeTruthy();
});

test('an invite that arrives while watching alone can still be joined', async () => {
  let current: object | null = null;
  ready(() => premiere({ session: current }), {
    'POST /premieres/sessions/5/join': () => {
      current = session({ by: 'them' });
      return [200, current];
    },
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(2_000);
  current = session({ status: 'inviting', started_at: null, by: 'them' });
  await wait(10_000);
  await fireEvent.press(screen.getByText('Join'));
  await wait(500);
  // Back to the first line, on the server's clock.
  expect(screen.getByTestId('line-0')).toBeTruthy();
  expect(screen.queryByTestId('line-1')).toBeNull();
});

test('joining an invite that has just lapsed says so, and the premiere stays', async () => {
  let status = 'inviting';
  ready(() => premiere({ session: session({ status, started_at: null, by: 'them' }) }), {
    'POST /premieres/sessions/5/join': () => {
      status = 'lapsed';
      return [410, { detail: 'The invite has lapsed' }];
    },
  });
  await start();
  await fireEvent.press(await screen.findByText('Join'));
  expect(await screen.findByText('The invite has lapsed')).toBeTruthy();
  expect(screen.getByText('Watch together')).toBeTruthy();
  expect(screen.queryByText("They're not here right now")).toBeNull(); // that is the inviter's
});

test('a recap that could not be saved is asked for again', async () => {
  let down = true;
  ready(undefined, {
    'POST /premieres/90/finished': () => (down ? [500, {}] : [200, recap]),
    'GET /premieres/90/recap': [409, { detail: 'No recap yet' }],
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(12_000);
  expect(screen.queryByTestId('recap')).toBeNull();
  down = false;
  await wait(6_000);
  expect(screen.getByTestId('recap')).toBeTruthy();
});

test('a recap read racing `finished` does not overwrite the full one', async () => {
  let saved = false;
  const later = <T,>(ms: number, reply: T) => new Promise<T>((done) => setTimeout(done, ms, reply));
  // As the server does: until the caller's `finished` is saved, moments carry no reactions.
  const unread = { ...recap, moments: [{ ...recap.moments[0], reactions: {} }] };
  ready(undefined, {
    'POST /premieres/90/finished': () =>
      later(1_000, null).then(() => {
        saved = true;
        return [200, recap];
      }),
    'GET /premieres/90/recap': () => {
      const body = saved ? recap : unread; // read when asked, delivered late
      return later(3_000, [200, body] as [number, unknown]);
    },
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(20_000);
  expect(within(screen.getByTestId('recap')).getByText('🥰')).toBeTruthy();
});

test.each([404, 410])('`finished` refused with %s is not sent again', async (status) => {
  ready(undefined, {
    'POST /premieres/90/finished': [status, {}],
    'GET /premieres/90/recap': [status, {}],
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(30_000);
  expect(screen.getByText('This premiere is no longer available')).toBeTruthy();
  expect(count('POST /premieres/90/finished')).toBe(1);
});

test('the question to ask in person can be reported, as the recap of this date', async () => {
  ready(undefined, { 'POST /reports': [201, { id: 1 }] });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(12_000);
  const ask = within(screen.getByTestId('ask-in-person'));
  await fireEvent.press(ask.getByText('Report this AI message'));
  await fireEvent.press(ask.getByText('Made something up'));
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'recap',
    target_id: 90,
    reason: 'Made something up',
  });
});

test('a withheld line has no reactions to give or show', async () => {
  const lines = [turns[0], { ...turns[1], text: 'This line was withheld', withheld: true }];
  ready(undefined, {
    'POST /premieres/90/solo': [200, { turns: lines, line_seconds: 3.5 }],
  });
  await start();
  await fireEvent.press(await screen.findByText('Watch on your own'));
  await wait(8_000);
  await fireEvent.press(line(1).getByText('This line was withheld'));
  expect(line(1).queryByText('😂')).toBeNull();
  await fireEvent.press(line(0).getByText('Mountains, obviously'));
  expect(line(0).getByText('😂')).toBeTruthy();
});
