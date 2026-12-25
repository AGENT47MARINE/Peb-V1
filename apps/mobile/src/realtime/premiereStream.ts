/** A premiere's Watch together session as it changes, and reactions as they are saved. */
import type { Reaction, Session } from '../api/premiere';
import { openStream } from './stream';

type Handlers = {
  onSession(session: Session): void;
  onReaction(reaction: Reaction): void;
  /** The recap was made or changed: read it again. */
  onRecap(): void;
  /** The session is over, the premiere is gone, or the stream was refused. */
  onEnd(): void;
};

/** Reactions up to id `after` are not sent again. Returns a function that closes it. */
export function openPremiereStream(dateId: number, after: number, handlers: Handlers) {
  return openStream(() => `/premieres/${dateId}/stream?after=${after}`, {
    onData(data) {
      const event = data as
        | { type: 'session'; session: Session }
        | ({ type: 'reaction' } & Reaction)
        | { type: 'recap' };
      if (event.type === 'session') {
        handlers.onSession(event.session);
      } else if (event.type === 'reaction') {
        after = Math.max(after, event.id);
        handlers.onReaction(event);
      } else if (event.type === 'recap') {
        handlers.onRecap();
      }
    },
    onDone: handlers.onEnd,
    onRefused: handlers.onEnd,
  });
}
