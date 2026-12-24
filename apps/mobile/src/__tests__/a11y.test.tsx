import { act, fireEvent, renderRouter, screen } from 'expo-router/testing-library';
import { Alert, StyleSheet } from 'react-native';

import { authStore } from '../auth/store';
import { premiere, turns } from './support/premiere';
import { serve, useFakeServer } from './support/server';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));
jest.mock('../realtime/events', () => ({
  startRealtime: jest.fn(() => jest.fn()),
  onActivity: jest.fn(() => () => {}),
}));

useFakeServer();
beforeEach(() => authStore.getState().signIn('t1'));
afterEach(() => jest.restoreAllMocks());

const start = (initialUrl: string) => renderRouter('./app', { initialUrl });
const wait = async (ms: number) => {
  for (let done = 0; done < ms; done += 500) await act(() => jest.advanceTimersByTimeAsync(500));
};

const nameless = { id: 3, first_name: '', is_synthetic: false, avatar_seed: 'x', photo_url: null };
const chat = { icebreaker: null, trailer_id: null, status: 'open', other: nameless, is_practice: false };

function openChat() {
  serve({
    'GET /chats/4': [200, chat],
    'GET /chats/4/messages': [200, []],
    'GET /chats': [200, [{ chat_id: 4, other: nameless, last_message: null, premiere: null }]],
  });
}

test('report and block links can be touched over at least 44 points', async () => {
  openChat();
  await start('/chat/4');
  await screen.findByText('Block');
  for (const name of ['Block', 'Report profile']) {
    const style = StyleSheet.flatten(screen.getByRole('button', { name }).props.style);
    expect(style.minHeight).toBeGreaterThanOrEqual(44);
    expect(style.minWidth).toBeGreaterThanOrEqual(44);
  }
});

test('a person with no name is "Someone" in the chat', async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  openChat();
  await start('/chat/4');
  expect(await screen.findByText('Someone')).toBeTruthy();
  await fireEvent.press(screen.getByText('Unmatch'));
  expect(alert.mock.calls[0][1]).toBe('This ends your chat with Someone for good.');
});

test('a person with no name is "Someone" in the chat list', async () => {
  openChat();
  await start('/chats');
  expect(await screen.findByText('Someone')).toBeTruthy();
});

test('a premiere with someone with no name, and lines that say how to react', async () => {
  serve({
    'GET /premieres/90': [200, premiere({ them: { first_name: '', is_synthetic: false } })],
    'POST /premieres/90/solo': [200, { turns, line_seconds: 3.5 }],
    'GET /premieres/90/reactions': [200, []],
  });
  await start('/premiere/90');
  expect(await screen.findByText('With Someone')).toBeTruthy();
  await fireEvent.press(screen.getByText('Watch on your own'));
  await wait(6_000);
  expect(screen.getByText('Someone')).toBeTruthy(); // who spoke the second line
  expect(screen.getAllByHintText('Tap to react')).toHaveLength(2);
});

test.each(['/login', '/signup'])('%s names its inputs', async (path) => {
  authStore.getState().signOut();
  await start(path);
  expect(await screen.findByLabelText('Username')).toBeTruthy();
  expect(screen.getByLabelText('PIN')).toBeTruthy();
});
