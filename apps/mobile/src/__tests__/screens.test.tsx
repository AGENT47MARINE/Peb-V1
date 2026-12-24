import { renderRouter, screen, fireEvent, act, waitFor } from 'expo-router/testing-library';
import { Alert } from 'react-native';

import { authStore } from '../auth/store';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));
jest.mock('../realtime/events', () => ({
  startRealtime: jest.fn(() => jest.fn()),
  onActivity: jest.fn(() => jest.fn()),
}));

const { startRealtime } = jest.requireMock('../realtime/events');
const fetchMock = jest.fn<Promise<Response>, [Request]>();
const realFetch = global.fetch;

const respond = (status: number, body?: unknown) =>
  fetchMock.mockImplementation(
    async () =>
      new Response(body === undefined ? null : JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
  );
const requests = () => fetchMock.mock.calls.map(([r]) => `${r.method} ${new URL(r.url).pathname}`);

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

async function fill(username: string, pin: string) {
  await fireEvent.changeText(screen.getByPlaceholderText('Username'), username);
  await fireEvent.changeText(screen.getByPlaceholderText('PIN (4–6 digits)'), pin);
}

test('a signed-out visitor sees the tester notice first', async () => {
  await renderRouter('./app');
  expect(screen).toHavePathname('/notice');
  expect(
    screen.getByText(
      'PEBBLIN test build. Everything you enter stays on the owner\'s laptop. Some profiles are AI personas, always marked "AI persona". You can ask for your data to be wiped anytime.',
    ),
  ).toBeTruthy();
  expect(
    screen.getByText('Every chat message from a real person is typed by that person.'),
  ).toBeTruthy();
  expect(startRealtime).not.toHaveBeenCalled();
});

test('sign-up signs in, starts onboarding and starts realtime', async () => {
  fetchMock.mockImplementationOnce(async () => Response.json({ token: 'new-token' }, { status: 201 }));
  fetchMock.mockImplementation(async () =>
    Response.json({ id: 1, ai_mode: 'off', onboarding_step: null, onboarding_complete: false }),
  );
  await renderRouter('./app');
  await fireEvent.press(screen.getByText('Create an account'));
  await fill(' asha ', '1234');
  await fireEvent.press(screen.getByText('Sign up'));

  await waitFor(() => expect(screen).toHavePathname('/consents'));
  expect(requests()).toEqual(['POST /auth/signup', 'GET /me']);
  await expect(fetchMock.mock.calls[0][0].json()).resolves.toEqual({ username: 'asha', pin: '1234' });
  expect(authStore.getState().token).toBe('new-token');
  expect(startRealtime).toHaveBeenCalledTimes(1);

  await act(async () => authStore.getState().signOut());
  await waitFor(() => expect(screen).toHavePathname('/notice'));
  expect(startRealtime.mock.results[0].value).toHaveBeenCalled();
});

test('a wrong PIN shows the server message and stays signed out', async () => {
  respond(401, { detail: 'Wrong username or PIN' });
  await renderRouter('./app', { initialUrl: '/login' });
  await fill('asha', '0000');
  await fireEvent.press(screen.getByText('Sign in'));
  expect(await screen.findByText('Wrong username or PIN')).toBeTruthy();
  expect(authStore.getState().token).toBeNull();
});

test('a locked account shows only the lockout alert', async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  respond(423, { retry_after_s: 60 });
  await renderRouter('./app', { initialUrl: '/login' });
  await fill('asha', '0000');
  await fireEvent.press(screen.getByText('Sign in'));
  await waitFor(() => expect(alert).toHaveBeenCalledWith('Too many tries. Try again in 1 min.'));
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a badly formed PIN is not sent', async () => {
  await renderRouter('./app', { initialUrl: '/signup' });
  await fill('asha', '12a');
  await fireEvent.press(screen.getByText('Sign up'));
  expect(screen.getByText('PIN must be 4 to 6 digits')).toBeTruthy();
  expect(fetchMock).not.toHaveBeenCalled();
});

test('an unreachable server is reported', async () => {
  fetchMock.mockRejectedValue(new TypeError('Network request failed'));
  await renderRouter('./app', { initialUrl: '/login' });
  await fill('asha', '1234');
  await fireEvent.press(screen.getByText('Sign in'));
  expect(await screen.findByText("Can't reach the server")).toBeTruthy();
});
