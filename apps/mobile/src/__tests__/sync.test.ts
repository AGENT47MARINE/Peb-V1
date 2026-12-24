import { createSync } from '../premiere/sync';

test('lineAt uses server offset', () => {
  const s = createSync({ started_at: 0, server_now: 10_000, n: 12 }, () => 4_000);
  expect(s.lineAt(4_000)).toBe(2);
});

test('rejoin dedupes', () => {
  let clock = 0;
  const s = createSync({ started_at: 0, server_now: 7_000, n: 12 }, () => clock);
  expect(s.take()).toEqual([0, 1, 2]);
  expect(s.take()).toEqual([]);
  clock = 7_000; // away for a while
  expect(s.onRejoin({ started_at: 0, server_now: 14_000, n: 12 })).toEqual([3, 4]);
  // A reply that is behind what was shown brings nothing back.
  expect(s.onRejoin({ started_at: 0, server_now: 10_500, n: 12 })).toEqual([]);
});

test('the pace is the server’s, with 3.5 s only when it is missing', () => {
  const at = (line_seconds?: number) =>
    createSync({ started_at: 0, server_now: 8_000, n: 12, line_seconds }, () => 0).lineAt(0);
  expect(at(2)).toBe(4);
  expect(at()).toBe(2);
});

test('the lead-in stays at line 0, and the last line gets its time before it ends', () => {
  const early = createSync({ started_at: 2_000, server_now: 0, n: 3, line_seconds: 1 }, () => 0);
  expect(early.lineAt(0)).toBe(0);
  expect(early.ended(4_999)).toBe(false);
  expect(early.lineAt(4_999)).toBe(2);
  expect(early.ended(5_000)).toBe(true);
});

test('reads the server’s timestamps, microseconds and all', () => {
  const s = createSync(
    {
      started_at: '2026-12-24T10:00:00.000000Z',
      server_now: '2026-12-24T10:00:07.123456+00:00',
      n: 12,
    },
    () => 0,
  );
  expect(s.lineAt(0)).toBe(2);
});

test('a late reply does not move the clock back: the largest offset sample is kept', () => {
  let clock = 0;
  const at = (server_now: number) => ({ started_at: 0, server_now, n: 12, line_seconds: 1 });
  const s = createSync(at(5_000), () => clock);
  expect(s.take()).toHaveLength(6);
  clock = 2_000; // the server is at 7 s; this reply left it 3 s ago
  s.onRejoin(at(4_000));
  expect(s.lineAt(2_000)).toBe(7);
  s.onRejoin(at(7_500)); // a faster reply than the first corrects the clock forward
  expect(s.lineAt(2_000)).toBe(7);
  expect(s.lineAt(2_500)).toBe(8);
});
