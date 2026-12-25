import { act, fireEvent, renderRouter, screen, waitFor } from 'expo-router/testing-library';

import { Alert, type AlertButton } from 'react-native';

import { authStore } from '../auth/store';
import { bodyOf, me, requests, serve, useFakeServer } from './support/server';
import { card, plainItem, trailerItem } from './support/drop';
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

const start = (url: string) => renderRouter('./app', { initialUrl: url });
const dropOf = (over: object): [number, object] => [
  200,
  { items: [], empty_reason: null, preparing_eta_min: null, ...over },
];
const press = (text: string) => fireEvent.press(screen.getByText(text));
/** No number that grades a person or a pair, however it is written. */
const noPercentages = () => {
  const text = shownText(screen.toJSON());
  expect(text).toContain('PEBBLIN'); // the scan did reach the screen
  expect(text).not.toMatch(/\d+\s?%/);
};

test('trailer card label, lines and report', async () => {
  serve({ 'GET /drop': dropOf({ items: [trailerItem()] }), 'POST /reports': [201, { id: 1 }] });
  await start('/drop');
  expect(await screen.findByText("AI-generated from your agents' date")).toBeTruthy();
  for (const text of [
    'Asha: Chai first, always',
    'Ravi: Only if it rains',
    'Asha: Then we walk',
    'Why you might click',
    'You both like chai.',
    'Worth knowing',
    'One of you plans, one does not.',
    'Ask about the rain.',
    'Ravi',
    '29 · 2–5 km',
  ]) {
    expect(screen.getByText(text)).toBeTruthy();
  }
  expect(screen.getByText('Interested')).toBeTruthy();
  expect(screen.getByText('Pass')).toBeTruthy();
  noPercentages();

  await press('Report this AI message');
  expect(requests()).not.toContain('POST /reports');
  await press('Made something up');
  expect(await screen.findByText('Reported. Thank you.')).toBeTruthy();
  await expect(bodyOf('POST /reports')).resolves.toEqual({
    target_kind: 'trailer',
    target_id: 41,
    reason: 'Made something up',
  });
});

test('worth knowing hidden when null', async () => {
  serve({ 'GET /drop': dropOf({ items: [trailerItem({ worth_knowing: null })] }) });
  await start('/drop');
  await screen.findByText('Why you might click');
  expect(screen.queryByText('Worth knowing')).toBeNull();
});

test('like label from server', async () => {
  serve({
    'GET /drop': dropOf({ items: [plainItem({ like_label: 'Send my agent' })] }),
    'POST /drop/8': [200, {}],
  });
  await start('/drop');
  expect(await screen.findByText('Send my agent')).toBeTruthy();
  expect(screen.getByText('My perfect Sunday')).toBeTruthy();
  expect(screen.getByText('A long walk')).toBeTruthy();
  expect(screen.getByText('Hiking')).toBeTruthy();
  expect(screen.queryByText('Interested')).toBeNull();
  await press('Send my agent');
  await expect(bodyOf('POST /drop/8')).resolves.toEqual({ action: 'like' });
  await waitFor(() => expect(requests().filter((r) => r === 'GET /drop')).toHaveLength(2));
});

test.each([
  ['Interested', 'interested'],
  ['Pass', 'pass'],
])('%s on a trailer is sent and the list reloaded', async (label, action) => {
  let items = [trailerItem()];
  serve({
    'GET /drop': () => dropOf({ items }),
    'POST /drop/7': () => {
      items = [];
      return [200, {}];
    },
  });
  await start('/drop');
  await fireEvent.press(await screen.findByText(label));
  await expect(bodyOf('POST /drop/7')).resolves.toEqual({ action });
  await waitFor(() => expect(screen.queryByText('Why you might click')).toBeNull());
});

test('AI personas are badged on both kinds of card', async () => {
  serve({
    'GET /drop': dropOf({
      items: [trailerItem({}, { is_synthetic: true }), plainItem({}, { is_synthetic: true })],
    }),
  });
  await start('/drop');
  await waitFor(() => expect(screen.getAllByText('AI persona')).toHaveLength(2));
  noPercentages();
});

test('a person with a photo gets it with the session token, and no badge', async () => {
  serve({ 'GET /drop': dropOf({ items: [plainItem({}, { avatar_seed: null, photo_url: '/photos/abc' })] }) });
  await start('/drop');
  const photo = await screen.findByLabelText('Photo of Meera');
  expect(photo.props.source).toEqual({
    uri: 'http://localhost:8000/photos/abc',
    headers: { Authorization: 'Bearer t1' },
  });
  expect(screen.queryByText('AI persona')).toBeNull();
});

test('only cards the server marks say "Trailer ready", and they are listed first', async () => {
  serve({
    'GET /drop': dropOf({
      items: [
        plainItem(),
        trailerItem({}, { first_name: 'Dev' }),
        { ...trailerItem({}, {}), item_id: 9, trailer_ready: true },
      ],
    }),
  });
  await start('/drop');
  expect(await screen.findByText('Trailer ready')).toBeTruthy();
  const names = screen.getAllByText(/^(Ravi|Meera|Dev)$/).map((n) => n.props.children);
  expect(names).toEqual(['Ravi', 'Meera', 'Dev']);
});

test('a card whose agents are on a date says so, and offers only Pass', async () => {
  serve({ 'GET /drop': dropOf({ items: [plainItem({ agent_on_date: true })] }) });
  await start('/drop');
  expect(await screen.findByText('Your agents are on a date. A trailer is coming.')).toBeTruthy();
  expect(screen.queryByText('Like')).toBeNull();
  expect(screen.getByText('Pass')).toBeTruthy();
});

test('missing profile facts are left out, not printed as null', async () => {
  serve({
    'GET /drop': dropOf({
      items: [plainItem({}, { age: null, distance_band: null, avatar_seed: null })],
    }),
  });
  await start('/drop');
  await screen.findByText('Meera');
  expect(shownText(screen.toJSON())).not.toMatch(/null|undefined/);
});

test('loading, then something to read even when there is nothing to show', async () => {
  let reply = (_: [number, object]) => {};
  serve({ 'GET /drop': () => new Promise<[number, object]>((resolve) => (reply = resolve)) });
  await start('/drop');
  expect(screen.getByText('Loading your drop…')).toBeTruthy();
  await act(async () => reply(dropOf({})));
  expect(await screen.findByText('Nothing to show right now. Check back later.')).toBeTruthy();
  expect(screen.queryByText('Loading your drop…')).toBeNull();
});

test('an onboarding refusal does not send a finished user into onboarding', async () => {
  serve({
    'GET /drop': dropOf({ items: [plainItem()] }),
    'POST /drop/8': [409, { detail: 'AI dates are turned off' }],
  });
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  await start('/drop');
  await fireEvent.press(await screen.findByText('Like'));
  await waitFor(() => expect(alert).toHaveBeenCalledWith('AI dates are turned off'));
  expect(screen).toHavePathname('/drop');
  alert.mockRestore();
});

describe('report and block on profile cards', () => {
  let buttons: AlertButton[];
  let alert: jest.SpyInstance;
  beforeEach(() => {
    buttons = [];
    alert = jest.spyOn(Alert, 'alert').mockImplementation((_t, _m, b) => void (buttons = b ?? []));
  });
  afterEach(() => alert.mockRestore());

  test.each([
    ['a plain card', plainItem(), 4],
    ['a trailer card', trailerItem(), 3],
  ])('%s reports the person', async (_, item, user_id) => {
    serve({ 'GET /drop': dropOf({ items: [item] }), 'POST /reports': [201, { id: 1 }] });
    await start('/drop');
    await fireEvent.press(await screen.findByText('Report profile'));
    await press('Fake profile');
    expect(await screen.findByText('Reported. Thank you.')).toBeTruthy();
    await expect(bodyOf('POST /reports')).resolves.toEqual({
      target_kind: 'user',
      target_id: user_id,
      reason: 'Fake profile',
    });
  });

  test.each([
    ['/drop', 'GET /drop', dropOf({ items: [trailerItem()] }), dropOf({})],
    ['/likes', 'GET /likes-you', [200, { items: [card()] }], [200, { items: [] }]],
  ])('%s: blocking asks first, then removes the card', async (url, route, before, after) => {
    let blocked = false;
    serve({
      [route]: () => (blocked ? after : before) as [number, object],
      'POST /users/3/block': () => {
        blocked = true;
        return [204];
      },
    });
    await start(url);
    await fireEvent.press(await screen.findByText('Block'));
    expect(alert).toHaveBeenCalledWith(
      'Block Ravi?',
      "You won't see each other again. This can't be undone.",
      expect.any(Array),
    );
    expect(buttons.map((b) => b.text)).toEqual(['Cancel', 'Block']);
    expect(requests()).not.toContain('POST /users/3/block');
    await act(async () => buttons[1].onPress!());
    await waitFor(() => expect(screen.queryByText('Ravi')).toBeNull());
    expect(requests()).toContain('POST /users/3/block');
  });
});

test.each([
  'No one nearby yet. Try widening your distance.',
  "That's today's drop. Next one at 9 pm.",
])('the empty reason is shown verbatim: %s', async (empty_reason) => {
  serve({ 'GET /drop': dropOf({ empty_reason }) });
  await start('/drop');
  expect(await screen.findByText(empty_reason)).toBeTruthy();
  noPercentages();
});

test('a drop being prepared says how long', async () => {
  serve({ 'GET /drop': dropOf({ preparing_eta_min: 4 }) });
  await start('/drop');
  expect(await screen.findByText('Your first drop is being prepared, about 4 min')).toBeTruthy();
});

test('an unreachable drop offers a retry', async () => {
  let down = true;
  serve({
    'GET /drop': () => {
      if (down) throw new TypeError('Network request failed');
      return dropOf({ empty_reason: 'Nothing' });
    },
  });
  await start('/drop');
  await screen.findByText("Can't reach the server");
  down = false;
  await press('Retry');
  expect(await screen.findByText('Nothing')).toBeTruthy();
});

test.each([
  ['/drop', 'GET /drop'],
  ['/likes', 'GET /likes-you'],
  ['/chats', 'GET /chats'],
])('%s: a server that answers with an error is not called unreachable', async (url, route) => {
  let reply: [number, object] = [409, { detail: 'Finish your profile first' }];
  serve({ [route]: () => reply });
  await start(url);
  expect(await screen.findByText('Finish your profile first')).toBeTruthy();
  reply = [500, {}];
  await press('Retry');
  expect(await screen.findByText('Something went wrong. Try again.')).toBeTruthy();
  expect(screen.queryByText("Can't reach the server")).toBeNull();
});

describe('full date', () => {
  const turns = [
    { id: 501, idx: 0, speaker: 'a', text: 'Chai first, always', flagged: false, you: 'b' },
    { id: 502, idx: 1, speaker: 'b', text: 'I own a tea farm', flagged: true, you: 'b' },
  ];

  test('opens from the trailer card, with every line reportable', async () => {
    serve({
      'GET /drop': dropOf({ items: [trailerItem({}, { is_synthetic: true })] }),
      'GET /dates/90/turns': [200, turns],
      'POST /reports': [201, { id: 1 }],
    });
    await start('/drop');
    await fireEvent.press(await screen.findByText('Read the full date'));
    await waitFor(() => expect(screen).toHavePathname('/date/90'));
    expect(await screen.findByText('Chai first, always')).toBeTruthy();
    expect(screen.getByText("AI-generated from your agents' date")).toBeTruthy();
    expect(screen.getByText('Your agent')).toBeTruthy();
    expect(screen.getByText("Ravi's agent")).toBeTruthy();
    // Their line only: the card behind this screen has a badge of its own.
    expect(screen.getByTestId('line-501')).toHaveTextContent(/AI persona/);
    expect(screen.getByTestId('line-502')).not.toHaveTextContent(/AI persona/);
    expect(screen.getByText('not confirmed: ask them')).toBeTruthy();
    const reports = screen.getAllByText('Report this AI message');
    noPercentages();

    await fireEvent.press(reports[reports.length - 1]);
    await press('Rude or unsafe');
    await waitFor(() => expect(requests()).toContain('POST /reports'));
    await expect(bodyOf('POST /reports')).resolves.toEqual({
      target_kind: 'turn',
      target_id: 502,
      reason: 'Rude or unsafe',
    });
  });

  test("shows the server's refusal", async () => {
    serve({ 'GET /dates/90/turns': [409, { detail: "The trailer isn't ready yet" }] });
    await start('/date/90?name=Ravi&synthetic=no');
    expect(await screen.findByText("The trailer isn't ready yet")).toBeTruthy();
  });

  test('is loading until the lines arrive', async () => {
    serve({ 'GET /dates/90/turns': () => new Promise<[number]>(() => {}) });
    await start('/date/90?name=Ravi&synthetic=no');
    expect(screen.getByText('Loading the date…')).toBeTruthy();
  });

  test('does not show a date without knowing whether to badge it', async () => {
    serve({ 'GET /dates/90/turns': [200, turns] });
    await start('/date/90');
    expect(await screen.findByText('Open this date from its trailer card.')).toBeTruthy();
    expect(screen.queryByText('Chai first, always')).toBeNull();
    expect(requests()).not.toContain('GET /dates/90/turns');
  });
});

describe('likes you', () => {
  test('a refused action is said in an alert, wherever the list is scrolled to', async () => {
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    serve({
      'GET /likes-you': [200, { items: [card()] }],
      'POST /likes-you/3': [410, { detail: 'They are no longer here' }],
    });
    await start('/likes');
    await fireEvent.press(await screen.findByText('Pass'));
    await waitFor(() => expect(alert).toHaveBeenCalledWith('They are no longer here'));
    await press('Pass'); // the same refusal again is said again
    await waitFor(() => expect(alert).toHaveBeenCalledTimes(2));
    alert.mockRestore();
  });

  test('shows plain cards, badged, and likes a person by their id', async () => {
    let items = [card({ is_synthetic: true })];
    serve({
      'GET /likes-you': () => [200, { items }],
      'POST /likes-you/3': () => {
        items = [];
        return [200, { item_id: 31, status: 'acted', chat_id: 5 }];
      },
    });
    await start('/likes');
    expect(await screen.findByText('AI persona')).toBeTruthy();
    noPercentages();
    await press('Like');
    await expect(bodyOf('POST /likes-you/3')).resolves.toEqual({ action: 'like' });
    expect(await screen.findByText('No likes yet.')).toBeTruthy();
  });

  test('passing is sent the same way', async () => {
    serve({
      'GET /likes-you': [200, { items: [card()] }],
      'POST /likes-you/3': [200, { item_id: 31, status: 'acted', chat_id: null }],
    });
    await start('/likes');
    await fireEvent.press(await screen.findByText('Pass'));
    await expect(bodyOf('POST /likes-you/3')).resolves.toEqual({ action: 'pass' });
  });

  test('is loading, then says when there is no one', async () => {
    let reply = (_: [number, object]) => {};
    serve({ 'GET /likes-you': () => new Promise<[number, object]>((resolve) => (reply = resolve)) });
    await start('/likes');
    expect(screen.getByText('Loading…')).toBeTruthy();
    await act(async () => reply([200, { items: [] }]));
    expect(await screen.findByText('No likes yet.')).toBeTruthy();
  });
});

test('the activity feed lists events as they arrive, without ids', async () => {
  serve({ 'GET /drop': dropOf({}) });
  await start('/activity');
  const send = (id: number, kind: string, payload: object) =>
    act(async () => {
      mockActivity.forEach((l) => l({ id: String(id), data: { id, kind, payload, created_at: 'x' } }));
    });
  await send(1, 'trailer_ready', { item_id: 7, date_id: 90 });
  await send(2, 'liked_you', { user_id: 3 });
  await send(2, 'liked_you', { user_id: 3 });
  await send(3, 'agent_wants_to_meet', {});
  await send(4, 'drop_ready', {});
  await send(5, 'something_new', {});
  const lines = ['Your drop is ready', "Someone's agent wants to meet yours", 'Someone likes you', 'Trailer ready'];
  expect(screen.getAllByTestId('activity').map((n) => n.props.accessibilityLabel)).toEqual(lines);
  await press('Trailer ready');
  await waitFor(() => expect(screen).toHavePathname('/drop'));
});

test('a finished user lands on the drop', async () => {
  serve({
    'GET /me': me({ onboarding_step: 'date-card', onboarding_complete: true }),
    'GET /drop': dropOf({}),
  });
  await start('/');
  await waitFor(() => expect(screen).toHavePathname('/drop'));
});
