import { authStore } from '../auth/store';
import { openDateStream } from '../realtime/dateStream';
import { FakeXHR, lastStream, liveStreams, sseDone, sseTurn, turn, useFakeXhr } from './support/xhr';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => {}),
  deleteItemAsync: jest.fn(async () => {}),
}));

useFakeXhr();

const onTurn = jest.fn();
const onDone = jest.fn();
const onRefused = jest.fn();
let stop: () => void;

beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  authStore.getState().signIn('t1');
});
afterEach(() => {
  stop();
  jest.useRealTimers();
});

function open(after = -1) {
  stop = openDateStream(7, after, { onTurn, onDone, onRefused });
  jest.advanceTimersByTime(1000);
}

test('the done event closes the stream for good, even as the response ends with it', () => {
  open();
  expect(lastStream().url).toBe('http://localhost:8000/dates/7/stream?after=-1');
  expect(lastStream().headers.Authorization).toBe('Bearer t1');
  lastStream().receive(sseTurn(turn(0, 'a', 'Hi')) + sseDone(), FakeXHR.DONE);
  jest.advanceTimersByTime(60_000);
  expect(onTurn).toHaveBeenCalledWith(turn(0, 'a', 'Hi'));
  expect(onDone).toHaveBeenCalledWith('done');
  expect(FakeXHR.all).toHaveLength(1);
});

test('a done event on an open response aborts it', () => {
  open();
  lastStream().receive(sseDone('failed'));
  expect(onDone).toHaveBeenCalledWith('failed');
  expect(liveStreams()).toHaveLength(0);
});

test('after a server error it reconnects from the last turn seen', () => {
  open();
  lastStream().receive(sseTurn(turn(0, 'a', 'Hi')));
  lastStream().end(503);
  jest.advanceTimersByTime(8_000);
  expect(FakeXHR.all).toHaveLength(2);
  expect(lastStream().url).toBe('http://localhost:8000/dates/7/stream?after=0');
});

test('a refused stream is reported and not retried', () => {
  open();
  lastStream().end(404);
  jest.advanceTimersByTime(60_000);
  expect(onRefused).toHaveBeenCalled();
  expect(FakeXHR.all).toHaveLength(1);
});
