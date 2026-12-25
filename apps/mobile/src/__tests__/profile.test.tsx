import { act, fireEvent, renderRouter, screen, waitFor } from 'expo-router/testing-library';
import { router } from 'expo-router';
import { Alert, type AlertButton } from 'react-native';

import { authStore } from '../auth/store';
import { consentStore } from '../onboarding/store';
import { feedStore } from '../realtime/feed';
import { bodyOf, me, requests, serve, useFakeServer } from './support/server';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));
jest.mock('../realtime/events', () => ({
  startRealtime: jest.fn(() => jest.fn()),
  onActivity: jest.fn(() => jest.fn()),
}));

useFakeServer();
let buttons: AlertButton[];
let alert: jest.SpyInstance;
beforeEach(() => {
  authStore.getState().signIn('t1');
  consentStore.setState({ userId: null, photo_analysis: true });
  buttons = [];
  alert = jest.spyOn(Alert, 'alert').mockImplementation((_t, _m, b) => void (buttons = b ?? []));
});
afterEach(() => alert.mockRestore());

/** `/me` and `/me/consents` over one set of choices, as the server keeps them. */
function account(over: object = {}) {
  let choices = { ai_mode: 'scout', watch_together: true, photo_analysis: true, ...over };
  serve({
    'GET /me': () => me(choices),
    'PUT /me/consents': async (request) => {
      choices = await request.json();
      if (choices.ai_mode === 'off') choices = { ...choices, watch_together: false };
      return [200, choices];
    },
  });
}

async function open() {
  await renderRouter('./app', { initialUrl: '/profile' });
  await screen.findByText('AI dates');
}
const press = (testID: string) => fireEvent.press(screen.getByTestId(testID));
const sent = () => requests().filter((r) => r === 'PUT /me/consents');
const selected = (testID: string) => screen.getByTestId(testID).props.accessibilityState.selected;

test.each([
  ['its own words', [503, { detail: 'Back in a minute' }], 'Back in a minute'],
  ['no words', [500, {}], 'Something went wrong. Try again.'],
  ['nothing at all', null, "Can't reach the server"],
])('a first load that fails with %s says what is true', async (_name, reply, message) => {
  serve({
    'GET /me': () => {
      if (!reply) throw new TypeError('Network request failed');
      return reply as [number, object];
    },
  });
  await renderRouter('./app', { initialUrl: '/profile' });
  expect(await screen.findByText(message as string)).toBeTruthy();
  account();
  await fireEvent.press(screen.getByText('Retry'));
  expect(await screen.findByText('AI dates')).toBeTruthy();
});

test('photo analysis off asks before deleting', async () => {
  account();
  await open();
  await press('photo-off');
  expect(alert).toHaveBeenCalledWith(
    expect.any(String),
    'This deletes your interest photos and the tags that came from them.',
    expect.any(Array),
  );
  expect(buttons.map((b) => b.text)).toEqual(['Cancel', 'Delete']);
  expect(sent()).toEqual([]);
  await act(async () => buttons[0].onPress?.());
  expect(sent()).toEqual([]);
  expect(selected('photo-on')).toBe(true);

  await press('photo-off');
  await act(async () => buttons[1].onPress!());
  await waitFor(() => expect(selected('photo-off')).toBe(true));
  await expect(bodyOf('PUT /me/consents')).resolves.toEqual({
    photo_analysis: false,
    ai_mode: 'scout',
    watch_together: true,
  });
  expect(consentStore.getState()).toMatchObject({ userId: 1, photo_analysis: false });
});

test('photo analysis on needs no confirmation', async () => {
  account({ photo_analysis: false });
  await open();
  await press('photo-on');
  await waitFor(() => expect(selected('photo-on')).toBe(true));
  expect(alert).not.toHaveBeenCalled();
});

test('Off hides Watch together and the practice date', async () => {
  account();
  await open();
  expect(screen.getByText('Redo the practice date')).toBeTruthy();
  await press('mode-off');
  await waitFor(() => expect(screen.queryByText('Watch together')).toBeNull());
  expect(screen.queryByText('Redo the practice date')).toBeNull();
  await expect(bodyOf('PUT /me/consents')).resolves.toEqual({
    photo_analysis: true,
    ai_mode: 'off',
    watch_together: true,
  });
});

test('Watch together can be switched off', async () => {
  account({ ai_mode: 'ask' });
  await open();
  await press('watch-off');
  await waitFor(() => expect(selected('watch-off')).toBe(true));
  await expect(bodyOf('PUT /me/consents')).resolves.toEqual({
    photo_analysis: true,
    ai_mode: 'ask',
    watch_together: false,
  });
});

test('a refused change shows why and keeps the old choice', async () => {
  account();
  serve({ 'PUT /me/consents': [409, { detail: 'Not now' }] });
  await open();
  await press('mode-ask');
  expect(await screen.findByText('Not now')).toBeTruthy();
  expect(selected('mode-scout')).toBe(true);
});

test('the practice date can be redone, or left', async () => {
  account();
  serve({ 'GET /practice/personas': [200, []] });
  await open();
  await fireEvent.press(screen.getByText('Redo the practice date'));
  await waitFor(() => expect(screen).toHavePathname('/practice'));
  await fireEvent.press(await screen.findByText('Back to profile'));
  await waitFor(() => expect(screen).toHavePathname('/profile'));
});

test('the date card is shown on request, and its style notes can be deleted', async () => {
  account();
  let notes = ['Keep it short'];
  serve({
    'GET /me/date-card': () => [
      200,
      {
        first_name: 'Asha', age_band: '25–29', region: 'Mumbai', interests: [], prompts: [],
        quickfire: [], pet_peeves: [], hot_takes: [], dealbreakers: {}, topics: {},
        style_summary: '', style_notes: notes, version: 1, hash: 'h',
      },
    ],
    'DELETE /me/style-notes/0': () => {
      notes = [];
      return [204];
    },
  });
  await open();
  expect(requests()).not.toContain('GET /me/date-card');
  await fireEvent.press(screen.getByText('View your date card'));
  await screen.findByText('Keep it short');
  await press('delete-note-0');
  await waitFor(() => expect(screen.queryByText('Keep it short')).toBeNull());
  expect(screen.getByText('None yet.')).toBeTruthy();
  expect(requests()).not.toContain('POST /me/date-card/build');
  expect(screen.queryByText('Confirm')).toBeNull();
});

test('the interest tags are shown on request, and at once from the activity feed', async () => {
  account();
  serve({
    'GET /me/tags': [200, [{ id: 1, tag_id: 'hiking', label: 'Hiking', status: 'accepted' }]],
    'GET /taxonomy': [200, []],
  });
  await open();
  expect(requests()).not.toContain('GET /me/tags');
  await fireEvent.press(screen.getByText('View your interest tags'));
  expect(await screen.findByText('Hiking')).toBeTruthy();
  await fireEvent.press(screen.getByText('Hide your interest tags'));
  expect(screen.queryByText('Hiking')).toBeNull();

  await act(async () => router.navigate('/activity'));
  await act(async () =>
    feedStore.setState({ events: [{ id: 1, kind: 'tags_ready', payload: {}, created_at: 'x' }] }),
  );
  // Twice: the second time, the profile is already there with its tags hidden.
  for (let visit = 0; visit < 2; visit++) {
    await fireEvent.press(screen.getByText('Your photo tags are ready'));
    await waitFor(() => expect(screen).toHavePathname('/profile'));
    expect(await screen.findByText('Hiking')).toBeTruthy();
    await fireEvent.press(screen.getByText('Hide your interest tags'));
    expect(screen.queryByText('Hiking')).toBeNull();
    await act(async () => router.navigate('/activity'));
  }
});

test('with photo analysis off there are no tags to view', async () => {
  account({ photo_analysis: false });
  await open();
  expect(screen.queryByText('View your interest tags')).toBeNull();
});

const dateCard = (style_notes: string[] = []) => ({
  first_name: 'Asha', age_band: '25–29', region: 'Mumbai', interests: [], prompts: [],
  quickfire: [], pet_peeves: [], hot_takes: [], dealbreakers: {}, topics: {},
  style_summary: '', style_notes, version: 1, hash: 'h',
});
const failedBuild: [number, object] = [409, { detail: 'x', state: 'failed' }];

test('a rebuild that failed can be tried again from the profile', async () => {
  account();
  let reply = failedBuild;
  serve({
    'GET /me/date-card': () => reply,
    'POST /me/date-card/build': () => {
      reply = [200, dateCard()];
      return [202, null];
    },
  });
  await open();
  await fireEvent.press(screen.getByText('View your date card'));
  expect(await screen.findByText("We couldn't write your date card.")).toBeTruthy();
  await fireEvent.press(screen.getByText('Try again'));
  await screen.findByText('None yet.', undefined, { timeout: 8_000 });
  expect(screen.queryByText('Try again')).toBeNull();
  await expect(bodyOf('POST /me/date-card/build')).resolves.toEqual({ provisional: false });
});

test('a card on screen stays when a later rebuild fails', async () => {
  account();
  let reply: [number, object] = [200, dateCard(['Keep it short'])];
  serve({ 'GET /me/date-card': () => reply });
  await open();
  await fireEvent.press(screen.getByText('View your date card'));
  await screen.findByText('Keep it short');
  reply = failedBuild;
  await screen.findByText("We couldn't update your date card.", undefined, { timeout: 8_000 });
  expect(screen.getByText('Keep it short')).toBeTruthy();
  expect(screen.getByText('Try again')).toBeTruthy();
});

test('a redone practice date ends back on the drop', async () => {
  account();
  serve({
    'GET /me': me({ onboarding_step: 'date-card', onboarding_complete: true }),
    'GET /practice/personas': [200, []],
    'POST /me/date-card/build': [202, null],
    'GET /me/date-card': [
      200,
      {
        first_name: 'Asha', age_band: '25–29', region: 'Mumbai', interests: [], prompts: [],
        quickfire: [], pet_peeves: [], hot_takes: [], dealbreakers: {}, topics: {},
        style_summary: '', style_notes: [], version: 1, hash: 'h',
      },
    ],
    'POST /me/date-card/confirm': [204],
    'GET /drop': [200, { items: [], empty_reason: 'Nothing today', preparing_eta_min: null }],
  });
  // As a finished user arrives: the home route sends them on to the drop.
  await renderRouter('./app', { initialUrl: '/' });
  await waitFor(() => expect(screen).toHavePathname('/drop'));
  await act(async () => router.navigate('/profile'));
  await fireEvent.press(await screen.findByText('Redo the practice date'));
  await waitFor(() => expect(screen).toHavePathname('/practice'));
  // The practice screen's Continue leads here.
  await act(async () => router.replace('/date-card'));
  await fireEvent.press(await screen.findByText('Confirm'));
  await waitFor(() => expect(screen).toHavePathname('/drop'));
});
