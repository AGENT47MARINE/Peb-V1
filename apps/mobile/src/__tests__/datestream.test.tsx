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

const PING = 'event: ping\ndata: {}\n\n';

test('pings keep the stream and are not turns', () => {
  open();
  for (let i = 0; i < 8; i++) {
    jest.advanceTimersByTime(15_000);
    lastStream().receive(PING);
  }
  expect(FakeXHR.all).toHaveLength(1);
  expect(onTurn).not.toHaveBeenCalled();
});

test('40 s of silence reconnects from the last turn seen', () => {
  open();
  lastStream().receive(sseTurn(turn(0, 'a', 'Hi')));
  jest.advanceTimersByTime(20_000);
  lastStream().receive(PING);
  jest.advanceTimersByTime(39_000);
  expect(FakeXHR.all).toHaveLength(1);
  jest.advanceTimersByTime(2_000);
  expect(FakeXHR.all).toHaveLength(2);
  expect(liveStreams()).toHaveLength(1);
  expect(lastStream().url).toBe('http://localhost:8000/dates/7/stream?after=0');
});

test('no reconnect after the stream is closed', () => {
  open();
  stop();
  jest.advanceTimersByTime(120_000);
  expect(FakeXHR.all).toHaveLength(1);
});

test('a garbled event is ignored, and a garbled done still ends the stream', () => {
  open();
  expect(() => lastStream().receive('data: {"idx"\n\ndata: null\n\n')).not.toThrow();
  lastStream().receive(sseTurn(turn(0, 'a', 'Hi')));
  expect(onTurn).toHaveBeenCalledTimes(1);
  lastStream().receive('event: done\ndata: {nope\n\n');
  expect(onDone).toHaveBeenCalledWith('failed');
  expect(liveStreams()).toHaveLength(0);
});
