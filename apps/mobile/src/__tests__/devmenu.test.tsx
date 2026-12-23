import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { Alert, type AlertButton } from 'react-native';

import { authStore } from '../auth/store';
import { DevMenu } from '../components/DevMenu';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));

const fetchMock = jest.fn<Promise<Response>, [Request]>();
const realFetch = global.fetch;
const requests = () => fetchMock.mock.calls.map(([r]) => `${r.method} ${new URL(r.url).pathname}`);

beforeAll(() => {
  global.fetch = fetchMock as unknown as typeof fetch;
});
afterAll(() => {
  global.fetch = realFetch;
});
beforeEach(() => {
  jest.clearAllMocks();
  fetchMock.mockImplementation(async () => new Response(null, { status: 204 }));
  authStore.getState().signIn('t1');
});

async function open() {
  await render(<DevMenu title="PEBBLIN" />);
  await fireEvent(screen.getByText('PEBBLIN'), 'longPress');
}

test('long-pressing the header calls the dev routes', async () => {
  await open();
  await fireEvent.press(screen.getByText('Refresh drop'));
  expect(await screen.findByText('Refresh drop: done')).toBeTruthy();
  await fireEvent.press(screen.getByText('Reset day'));
  expect(await screen.findByText('Reset day: done')).toBeTruthy();
  await fireEvent.changeText(screen.getByPlaceholderText('Synthetic user id'), '42');
  await fireEvent.press(screen.getByText('Force synthetic interest'));
  expect(requests()).toEqual([
    'POST /dev/drop/refresh',
    'POST /dev/reset-day',
    'POST /dev/synthetic/42/interested',
  ]);
  expect(await screen.findByText('Force synthetic interest: done')).toBeTruthy();
});

test('a refused dev route is reported', async () => {
  fetchMock.mockImplementation(async () => new Response('{}', { status: 404 }));
  await open();
  await fireEvent.press(screen.getByText('Reset day'));
  expect(await screen.findByText('Reset day: failed (404)')).toBeTruthy();
});

test('wiping asks first, then deletes and signs out', async () => {
  let buttons: AlertButton[] = [];
  jest.spyOn(Alert, 'alert').mockImplementation((_t, _m, b) => {
    buttons = b ?? [];
  });
  await open();
  await fireEvent.press(screen.getByText('Wipe my data'));
  expect(fetchMock).not.toHaveBeenCalled();

  await act(async () => buttons.find((b) => b.style === 'destructive')!.onPress!());
  expect(requests()).toEqual(['DELETE /dev/me']);
  expect(authStore.getState().token).toBeNull();
});

test('nothing opens in a release build', async () => {
  const dev = __DEV__;
  (globalThis as unknown as { __DEV__: boolean }).__DEV__ = false;
  try {
    await open();
    expect(screen.queryByText('Refresh drop')).toBeNull();
  } finally {
    (globalThis as unknown as { __DEV__: boolean }).__DEV__ = dev;
  }
});
