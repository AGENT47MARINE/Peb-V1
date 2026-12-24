/**
 * Which line a Watch together session is on, by the server's clock: the same formula as
 * `current_line` in pebblin_core/premiere.py, so both phones show the same line.
 */

/** Milliseconds, or the server's ISO timestamp. */
type Time = number | string;

export type SyncSession = {
  started_at: Time | null;
  /** The server's clock when the session was sent. */
  server_now: Time;
  n: number;
  line_seconds?: number;
};

const LINE_SECONDS = 3.5;

/** Python sends microseconds; not every engine reads more than milliseconds. */
const millis = (time: Time) =>
  typeof time === 'number' ? time : Date.parse(time.replace(/(\.\d{3})\d+/, '$1'));

export function createSync(session: SyncSession, now: () => number = Date.now) {
  let current = session;
  let offset = millis(session.server_now) - now();
  let lastShown = -1;

  const elapsed = (t: number) =>
    current.started_at === null ? 0 : (t + offset - millis(current.started_at)) / 1000;
  const pace = () => current.line_seconds ?? LINE_SECONDS;

  /** The line every phone shows at `t` on this phone's clock. 0 during the lead-in. */
  const lineAt = (t: number) =>
    Math.max(0, Math.min(current.n - 1, Math.floor(elapsed(t) / pace())));

  /** The lines that came due since the last call. */
  function take(t = now()): number[] {
    const fresh: number[] = [];
    while (lastShown < lineAt(t)) fresh.push(++lastShown);
    return fresh;
  }

  return {
    lineAt,
    take,
    /** The last line has had its time. */
    ended: (t = now()) => elapsed(t) >= current.n * pace(),
    /**
     * With the session as just fetched, returns only new lines. A reply's `server_now` is
     * old by the time it arrives, never early, so the largest offset seen in the session
     * is the closest to the truth.
     */
    onRejoin(fetched: SyncSession): number[] {
      current = fetched;
      offset = Math.max(offset, millis(fetched.server_now) - now());
      return take();
    },
  };
}
