import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { TurnPlayer } from '../components/TurnPlayer';
import { turn } from './support/xhr';

const turns = [turn(0, 'a', 'Hi, I am Asha'), turn(1, 'b', 'Hello there', true), turn(2, 'a', '[message withheld]')];
const tick = (ms: number) => act(async () => void jest.advanceTimersByTime(ms));
const props = { otherName: 'Ravi', otherIsSynthetic: true };

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test('a typing indicator of 1.2s comes before each line, and lines are 3.5s apart', async () => {
  await render(<TurnPlayer {...props} turns={turns} stream={false} />);
  await tick(0);
  expect(screen.getByTestId('typing')).toBeTruthy();
  await tick(1199);
  expect(screen.queryByText('Hi, I am Asha')).toBeNull();
  await tick(1);
  expect(screen.getByText('Hi, I am Asha')).toBeTruthy();
  expect(screen.queryByTestId('typing')).toBeNull();

  await tick(2299);
  expect(screen.queryByTestId('typing')).toBeNull();
  await tick(1);
  expect(screen.getByTestId('typing')).toBeTruthy();
  await tick(1199);
  expect(screen.queryByText('Hello there')).toBeNull();
  await tick(1);
  expect(screen.getByText('Hello there')).toBeTruthy();
});

async function playAll() {
  for (let i = 0; i < 4; i++) await tick(3500);
}

test('flagged lines are labelled, personas are badged, withheld lines show as sent', async () => {
  const onFinished = jest.fn();
  await render(<TurnPlayer {...props} turns={turns} stream={false} onFinished={onFinished} />);
  expect(onFinished).not.toHaveBeenCalled();
  await playAll();
  expect(screen.getAllByText('not confirmed: ask them')).toHaveLength(1);
  expect(screen.getAllByText('AI persona')).toHaveLength(1);
  expect(screen.getByText('[message withheld]')).toBeTruthy();
  expect(onFinished).toHaveBeenCalled();
});

test('only your own lines answer a long press', async () => {
  const onLongPress = jest.fn();
  await render(<TurnPlayer {...props} turns={turns} stream={false} onLongPressOwnLine={onLongPress} />);
  await playAll();
  await fireEvent(screen.getByText('Hello there'), 'longPress');
  expect(onLongPress).not.toHaveBeenCalled();
  await fireEvent(screen.getByText('Hi, I am Asha'), 'longPress');
  expect(onLongPress).toHaveBeenCalledWith(turns[0]);
});

test('while the date is still running it keeps typing, and plays a late line after 1.2s', async () => {
  const onFinished = jest.fn();
  const view = await render(<TurnPlayer {...props} turns={[]} stream onFinished={onFinished} />);
  expect(screen.getByTestId('typing')).toBeTruthy();
  await tick(20_000);
  await view.rerender(<TurnPlayer {...props} turns={turns.slice(0, 1)} stream onFinished={onFinished} />);
  await tick(1200);
  expect(screen.getByText('Hi, I am Asha')).toBeTruthy();
  expect(screen.getByTestId('typing')).toBeTruthy();
  expect(onFinished).not.toHaveBeenCalled();
});
