import { act, fireEvent, renderRouter, screen, waitFor } from 'expo-router/testing-library';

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

test('trailers are marked "Trailer ready" and listed first', async () => {
  serve({ 'GET /drop': dropOf({ items: [plainItem(), trailerItem()] }) });
  await start('/drop');
  expect(await screen.findByText('Trailer ready')).toBeTruthy();
  expect(screen.getAllByText(/^(Ravi|Meera)$/).map((n) => n.props.children)).toEqual(['Ravi', 'Meera']);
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
  serve({ 'GET /drop': () => (down ? [500, {}] : dropOf({ empty_reason: 'Nothing' })) });
  await start('/drop');
  await screen.findByText("Can't reach the server");
  down = false;
  await press('Retry');
  expect(await screen.findByText('Nothing')).toBeTruthy();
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
    await start('/date/90');
    expect(await screen.findByText("The trailer isn't ready yet")).toBeTruthy();
  });
});

describe('likes you', () => {
  test('shows plain cards, badged, and likes one that is in the list', async () => {
    serve({
      'GET /likes-you': [200, [card({ is_synthetic: true }), plainItem({}, { first_name: 'Dev' })]],
      'POST /drop/8': [200, {}],
    });
    await start('/likes');
    expect(await screen.findByText('AI persona')).toBeTruthy();
    expect(screen.getByText('Dev')).toBeTruthy();
    // Only the card with an item can be acted on.
    expect(screen.getAllByText('Like')).toHaveLength(1);
    await press('Like');
    await expect(bodyOf('POST /drop/8')).resolves.toEqual({ action: 'like' });
    noPercentages();
  });

  test('says when there is no one', async () => {
    serve({ 'GET /likes-you': [200, []] });
    await start('/likes');
    expect(await screen.findByText('No likes yet.')).toBeTruthy();
  });
});

test('the activity feed lists events as they arrive, without ids', async () => {
  serve({ 'GET /drop': dropOf({}) });
  await start('/activity');
  expect(screen.getByText('Nothing yet.')).toBeTruthy();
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
