import { act, fireEvent, renderRouter, screen, waitFor, within } from 'expo-router/testing-library';
import { Alert, KeyboardAvoidingView, StyleSheet } from 'react-native';

import { authStore } from '../auth/store';
import { persona, premiere, recap, turns } from './support/premiere';
import { bodyOf, requests, serve, useFakeServer } from './support/server';
import { shownText } from './support/shown';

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
beforeEach(() => {
  mockActivity.clear();
  authStore.getState().signIn('t1');
});
afterEach(() => jest.restoreAllMocks());

const start = (url = '/chat/4') => renderRouter('./app', { initialUrl: url });
/** In steps, so that effects run between one timer and the next, as on a phone. */
const wait = async (ms: number) => {
  for (let done = 0; done < ms; done += 500) await act(() => jest.advanceTimersByTimeAsync(500));
};
const press = (text: string) => fireEvent.press(screen.getByText(text));
const posts = () => requests().filter((r) => r.startsWith('POST'));
const noPercentages = (seen: string) => {
  const text = shownText(screen.toJSON());
  expect(text).toContain(seen); // the scan did reach the screen
  expect(text).not.toMatch(/\d+\s?%/);
};

const other = { id: 3, first_name: 'Ravi', is_synthetic: false, avatar_seed: 'ravi', photo_url: null };
const kabir = { ...other, first_name: 'Kabir', is_synthetic: true };
const chat = (over: object = {}) => ({
  icebreaker: 'Did the kite come down?',
  status: 'open',
  other,
  is_practice: false,
  ...over,
});
const message = (id: number, sender: 'me' | 'them', body: string, is_ai = false) => ({
  id,
  sender,
  body,
  is_ai,
});
const summary = (over: object = {}) => ({
  chat_id: 4,
  other,
  last_message: null,
  premiere: null,
  ...over,
});

function open(over: Parameters<typeof serve>[0] = {}) {
  serve({
    'GET /chats/4': [200, chat()],
    'GET /chats/4/messages': [200, []],
    'GET /chats': [200, [summary()]],
    ...over,
  });
}

test('icebreaker never auto-sent', async () => {
  const sent: object[] = [];
  open({
    'GET /chats/4/messages': () => [200, sent],
    'POST /chats/4/messages': async (request) => {
      sent.push(message(1, 'me', (await request.json()).body));
      return [201, { ...message(1, 'me', 'x'), removed_notice: [] }];
    },
  });
  await start();
  await screen.findByText('Did the kite come down?');
  await wait(30_000);
  expect(posts()).toEqual([]);
  expect(screen.getByLabelText('Message').props.value).toBe('');

  await press('Did the kite come down?'); // puts it in the box, for the user to send
  expect(screen.getByLabelText('Message').props.value).toBe('Did the kite come down?');
  expect(posts()).toEqual([]);

  await press('Send');
  await expect(bodyOf('POST /chats/4/messages')).resolves.toEqual({
    body: 'Did the kite come down?',
  });
  await waitFor(() => expect(screen.getByLabelText('Message').props.value).toBe(''));
  expect(screen.queryByText('Suggested first message')).toBeNull();
  expect(screen.queryByText('AI persona')).toBeNull();
  expect(screen.queryByText('Practice chat with an AI persona')).toBeNull();
  expect(screen.queryByText('Report this AI message')).toBeNull();
  noPercentages('Ravi');
});

test('new messages are asked for after the last one, and none appears twice', async () => {
  const urls: string[] = [];
  open({
    'GET /chats/4/messages': (request) => {
      const after = new URL(request.url).searchParams.get('after_id');
      urls.push(after!);
      return [200, after === '0' ? [message(7, 'them', 'Hello')] : [message(9, 'them', 'Still?')]];
    },
  });
  await start();
  await screen.findByText('Hello');
  await wait(7_000);
  expect(urls.slice(0, 2)).toEqual(['0', '7']);
  expect(screen.getAllByText('Still?')).toHaveLength(1);
});

test('a persona chat is badged, says it is practice, and its replies can be reported', async () => {
  open({
    'GET /chats/4': [200, chat({ other: kabir, is_practice: true })],
    'GET /chats/4/messages': [
      200,
      [message(1, 'me', 'Hi'), message(2, 'them', 'Monsoon fan?', true)],
    ],
    'POST /reports': [201, { id: 1 }],
  });
  await start();
  expect(await screen.findByText('Monsoon fan?')).toBeTruthy();
  expect(screen.getAllByText('AI persona')).toHaveLength(2); // the fixed header and the profile
  expect(screen.getByText('Practice chat with an AI persona')).toBeTruthy();
  expect(screen.getAllByText('Report this AI message')).toHaveLength(1);
  await press('Report this AI message');
  await press('Made something up');
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'persona_reply',
    target_id: 2,
    reason: 'Made something up',
  });
});

test('the premiere card while it is being made', async () => {
  open({
    'GET /chats': [200, [summary({ premiere: { date_id: 90, status: 'generating', title: 'x' } })]],
    'GET /premieres/90': [200, premiere({ status: 'generating', eta_min: 3 })],
  });
  await start();
  expect(
    await screen.findByText('Your agents are still on their date, about 3 min'),
  ).toBeTruthy();
});

test('the ready premiere card opens the premiere, and the recap follows a viewing', async () => {
  let watched = false;
  open({
    'GET /chats/4': [200, chat({ other: kabir, is_practice: true })],
    'GET /chats': [200, [summary({ premiere: { date_id: 90, status: 'ready', title: 'x' } })]],
    'GET /premieres/90': [200, premiere({ them: persona })],
    'GET /premieres/90/recap': () => (watched ? [200, recap] : [409, { detail: 'No recap yet' }]),
    'POST /premieres/90/solo': [200, { turns, line_seconds: 3.5 }],
  });
  await start();
  await screen.findByText('Your agents went on a date: Planning a weekend trip');
  expect(screen.queryByTestId('recap')).toBeNull();

  watched = true;
  await wait(11_000);
  const card = within(await screen.findByTestId('recap'));
  expect(card.getByText('Window or aisle?')).toBeTruthy();
  expect(card.getAllByText('Report this AI message')).toHaveLength(2); // a moment, the question
  noPercentages('weekend trip');

  await press('Your agents went on a date: Planning a weekend trip');
  await waitFor(() => expect(screen).toHavePathname('/premiere/90'));
});

test('a premiere that failed leaves no card', async () => {
  open({
    'GET /chats': [200, [summary({ premiere: { date_id: 90, status: 'unavailable', title: 'x' } })]],
  });
  await start();
  await screen.findByText('Did the kite come down?');
  expect(screen.queryByText(/Your agents/)).toBeNull();
  expect(requests()).not.toContain('GET /premieres/90');
});

test.each([
  ['Unmatch', 'POST /chats/4/unmatch'],
  ['Block', 'POST /users/3/block'],
])('%s asks first', async (label, route) => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  open({ [route]: [204], 'GET /chats': [200, []] });
  await start();
  await fireEvent.press(await screen.findByText(label));
  expect(posts()).toEqual([]);
  const buttons = alert.mock.calls[0][2]!;
  expect(buttons.map((b) => b.text)).toEqual(['Cancel', label]);
  await act(async () => buttons[1].onPress?.());
  await waitFor(() => expect(posts()).toEqual([route]));
  await waitFor(() => expect(screen).toHavePathname('/chats'));
});

test('the person can be reported', async () => {
  open({ 'POST /reports': [201, { id: 1 }] });
  await start();
  await fireEvent.press(await screen.findByText('Report profile'));
  await press('Rude or unsafe');
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'user',
    target_id: 3,
    reason: 'Rude or unsafe',
  });
});

test('a send to a chat that has closed shows that, not an error loop', async () => {
  let status = 'open';
  open({
    'GET /chats/4': () => [200, chat({ status })],
    'POST /chats/4/messages': () => {
      status = 'closed';
      return [409, { detail: 'This chat has ended' }];
    },
  });
  await start();
  await fireEvent.changeText(await screen.findByLabelText('Message'), 'Hi');
  await press('Send');
  expect(await screen.findByText('This chat has ended')).toBeTruthy();
  expect(screen.queryByLabelText('Message')).toBeNull();
  expect(screen.queryByText('Suggested first message')).toBeNull();
  const asked = requests().length;
  await wait(60_000);
  expect(requests()).toHaveLength(asked);
});

test('a refused message to a persona shows why and keeps the words', async () => {
  open({
    'POST /chats/4/messages': [422, { field: 'body', message: "Let's keep it kind" }],
  });
  await start();
  await fireEvent.changeText(await screen.findByLabelText('Message'), 'something');
  await press('Send');
  expect(await screen.findByText("Let's keep it kind")).toBeTruthy();
  expect(screen.getByLabelText('Message').props.value).toBe('something');
});

test('words typed while a message is being sent are kept', async () => {
  let sent = () => {};
  open({
    'POST /chats/4/messages': () =>
      new Promise<[number, object]>((resolve) => {
        sent = () => resolve([201, { ...message(9, 'me', 'Hi'), removed_notice: [] }]);
      }),
  });
  await start();
  await fireEvent.changeText(await screen.findByLabelText('Message'), 'Hi');
  await press('Send');
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Hi, and one more thing');
  await act(async () => sent());
  await wait(500);
  expect(screen.getByLabelText('Message').props.value).toBe('Hi, and one more thing');

  await press('Send');
  await act(async () => sent());
  await wait(500);
  expect(screen.getByLabelText('Message').props.value).toBe('');
});

// What the keyboard does with it can only be seen on a phone.
test('the composer is told how tall the header above it is', async () => {
  const offsets: unknown[] = [];
  const render = KeyboardAvoidingView.prototype.render;
  jest.spyOn(KeyboardAvoidingView.prototype, 'render').mockImplementation(function (this: {
    props: { keyboardVerticalOffset?: number };
  }) {
    offsets.push(this.props.keyboardVerticalOffset);
    return render.call(this);
  });
  open();
  await start();
  await screen.findByLabelText('Message');
  expect(offsets[offsets.length - 1]).toBeGreaterThan(0);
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
  open({ 'GET /chats/4': fail });
  await start();
  expect(await screen.findByText(text as string)).toBeTruthy();
});

test('a chat that is not there', async () => {
  serve({ 'GET /chats/4': [404, {}], 'GET /chats/4/messages': [404, {}], 'GET /chats': [200, []] });
  await start();
  expect(await screen.findByText("This chat isn't available")).toBeTruthy();
});

test('the chat list badges personas and opens a chat', async () => {
  serve({
    'GET /chats': [
      200,
      [
        summary({ chat_id: 5, other: kabir, last_message: message(2, 'them', 'Monsoon fan?', true) }),
        summary({ last_message: message(1, 'me', 'See you') }),
      ],
    ],
  });
  open();
  serve({
    'GET /chats': [
      200,
      [
        summary({ chat_id: 5, other: kabir, last_message: message(2, 'them', 'Monsoon fan?', true) }),
        summary({ last_message: message(1, 'me', 'See you') }),
      ],
    ],
  });
  await start('/chats');
  expect(await screen.findByText('Monsoon fan?')).toBeTruthy();
  expect(screen.getByText('You: See you')).toBeTruthy();
  expect(screen.getAllByText('AI persona')).toHaveLength(1);
  noPercentages('PEBBLIN');
  await press('Ravi');
  await waitFor(() => expect(screen).toHavePathname('/chat/4'));
});

test('the whole chat card is tappable: its padding is on the button', async () => {
  serve({ 'GET /chats': [200, [summary({ last_message: message(1, 'me', 'See you') })]] });
  await start('/chats');
  const row = await screen.findByRole('button', { name: /Ravi/ });
  const tap = StyleSheet.flatten(row.props.style);
  expect(tap.padding).toBeGreaterThanOrEqual(16);
  // The bordered card around it adds no padding of its own, so no edge of it misses a tap.
  let box = row.parent;
  while (box && StyleSheet.flatten(box.props.style)?.borderWidth === undefined) box = box.parent;
  expect(box).toBeTruthy();
  expect(StyleSheet.flatten(box?.props.style).padding ?? 0).toBe(0);
});

test('an empty chat list says so', async () => {
  serve({ 'GET /chats': [200, []] });
  await start('/chats');
  expect(await screen.findByText('No chats yet.')).toBeTruthy();
});

test.each([
  ['chat_opened', { chat_id: 4 }, 'A chat opened', '/chat/4'],
  ['message', { chat_id: 4 }, 'New message', '/chat/4'],
  ['premiere_ready', { date_id: 90 }, 'Your premiere is ready', '/premiere/90'],
  ['watch_missed', { date_id: 90 }, 'You missed an invite to watch together', '/premiere/90'],
])('the activity event %s leads there', async (kind, payload, text, path) => {
  open({ 'GET /premieres/90': [200, premiere()] });
  await start('/activity');
  await act(async () =>
    mockActivity.forEach((l) => l({ id: '1', data: { id: 1, kind, payload } })),
  );
  await press(text);
  await waitFor(() => expect(screen).toHavePathname(path));
});

test('a closed chat can still block and report, but not unmatch', async () => {
  open({ 'GET /chats/4': [200, chat({ status: 'closed' })], 'GET /chats': [200, []] });
  await start();
  await screen.findByText('This chat has ended');
  expect(screen.getByText('Block')).toBeTruthy();
  expect(screen.getByText('Report profile')).toBeTruthy();
  expect(screen.queryByText('Unmatch')).toBeNull();
});

test('a recap with empty reactions shows its moments and no emoji', async () => {
  open({
    'GET /chats': [200, [summary({ premiere: { date_id: 90, status: 'ready', title: 'x' } })]],
    'GET /premieres/90': [200, premiere()],
    'GET /premieres/90/recap': [
      200,
      { ...recap, moments: [{ ...recap.moments[0], reactions: {} }] },
    ],
    'POST /premieres/90/solo': [200, { turns, line_seconds: 3.5 }],
  });
  await start();
  const card = within(await screen.findByTestId('recap'));
  expect(card.getByText('Beaches or nothing')).toBeTruthy();
  expect(card.queryByText(/So me|Not me|😂|🥰|😬/u)).toBeNull();
});

test('a persona stays badged above a long thread, outside what scrolls', async () => {
  const thread = Array.from({ length: 30 }, (_, i) =>
    message(i + 1, i % 2 ? 'them' : 'me', `line ${i + 1}`, i % 2 === 1),
  );
  open({
    'GET /chats/4': [200, chat({ other: kabir, is_practice: true })],
    'GET /chats/4/messages': [200, thread],
  });
  await start();
  await screen.findByText('line 30');
  const header = within(screen.getByTestId('chat-header'));
  expect(header.getByText('Kabir')).toBeTruthy();
  expect(header.getByText('AI persona')).toBeTruthy();
  expect(within(screen.getByTestId('thread')).queryByTestId('chat-header')).toBeNull();
  expect(within(screen.getByTestId('thread')).getByText('line 1')).toBeTruthy();
});

test('a person who is not a persona gets no fixed badge header', async () => {
  open();
  await start();
  await screen.findByText('Ravi');
  expect(screen.queryByTestId('chat-header')).toBeNull();
});

test('the icebreaker can be reported as part of its trailer', async () => {
  open({
    'GET /chats/4': [200, chat({ trailer_id: 41 })],
    'POST /reports': [201, { id: 1 }],
  });
  await start();
  await fireEvent.press(await screen.findByText('Report this AI message'));
  await press('Made something up');
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'trailer',
    target_id: 41,
    reason: 'Made something up',
  });
});

test('an icebreaker with no trailer has nothing to report', async () => {
  open({ 'GET /chats/4': [200, chat({ trailer_id: null })] });
  await start();
  await screen.findByText('Did the kite come down?');
  expect(screen.queryByText('Report this AI message')).toBeNull();
});

test('a persona preview line in the chat list can be reported without opening the chat', async () => {
  serve({
    'GET /chats': [
      200,
      [
        summary({ chat_id: 5, other: kabir, last_message: message(2, 'them', 'Monsoon fan?', true) }),
        summary({ last_message: message(1, 'them', 'See you') }),
      ],
    ],
    'POST /reports': [201, { id: 1 }],
  });
  await start('/chats');
  await screen.findByText('Monsoon fan?');
  expect(screen.getAllByText('Report this AI message')).toHaveLength(1);
  await press('Report this AI message');
  await press('Made something up');
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'persona_reply',
    target_id: 2,
    reason: 'Made something up',
  });
  expect(screen).toHavePathname('/chats');
});

test('a premiere that is not found is not asked for again', async () => {
  open({
    'GET /chats': [200, [summary({ premiere: { date_id: 90, status: 'ready', title: 'x' } })]],
    'GET /premieres/90': [404, {}],
  });
  await start();
  await screen.findByText('Did the kite come down?');
  await wait(60_000);
  expect(requests().filter((r) => r === 'GET /premieres/90')).toHaveLength(1);
  expect(screen.queryByText(/Your agents/)).toBeNull();
});
