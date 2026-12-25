/** The premiere: watched alone, or together on the server's clock (spec 5.8). */
import { router, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Text, View } from 'react-native';

import {
  getLines,
  getPremiere,
  getReactions,
  getRecap,
  inviteTogether,
  joinSession,
  markFinished,
  postReaction,
  type PremiereView,
  type Reaction,
  type ReactionKind,
  type Recap,
  type Session,
} from '../../src/api/premiere';
import { AiPersonaBadge } from '../../src/components/AiPersonaBadge';
import { TurnPlayer } from '../../src/components/TurnPlayer';
import { ApiError, failureOf, useSubmit } from '../../src/onboarding/submit';
import { ErrorText, Heading, Page, styles } from '../../src/onboarding/ui';
import { ReactionBar } from '../../src/premiere/ReactionBar';
import { RecapCard } from '../../src/premiere/RecapCard';
import { createSync } from '../../src/premiere/sync';
import type { Turn } from '../../src/realtime/dateStream';
import { useForegroundEffect, usePoll } from '../../src/realtime/foreground';
import { openPremiereStream } from '../../src/realtime/premiereStream';

const VIEW_MS = 10_000;
const REACTIONS_MS = 5_000;
const TICK_MS = 250;

export default function Premiere() {
  const id = Number(useLocalSearchParams<{ id: string }>().id);
  const [view, setView] = useState<PremiereView>();
  const [session, setSession] = useState<Session | null>(null);
  const [mode, setMode] = useState<'choose' | 'solo' | 'together'>('choose');
  const [turns, setTurns] = useState<Turn[]>();
  const [reactions, setReactions] = useState<Reaction[]>([]);
  const [line, setLine] = useState(-1);
  const [ended, setEnded] = useState(false);
  const [finished, setFinished] = useState(false);
  const [recap, setRecap] = useState<Recap>();
  const [recapCue, setRecapCue] = useState(0); // raised when the stream says to read it again
  const [open, setOpen] = useState<number | null>(null);
  const [gone, setGone] = useState(false);
  const [problem, setProblem] = useState<string | null>(null); // why the last load failed
  const [waitedFor, setWaitedFor] = useState<number>();
  const pace = useRef(3500);
  const sync = useRef<{ id: number; clock: ReturnType<typeof createSync> } | null>(null);
  const seen = useRef(0); // the last reaction the stream sent
  const asked = useRef(0);
  const recapsAsked = useRef(0);
  const recapShown = useRef(0); // which of those requests the recap on screen came from
  const over = useRef(false);
  const { busy, failure, submit } = useSubmit();

  /** A session just sent by the server, with its clock. */
  const apply = useCallback((next: Session | null) => {
    setSession(next);
    if (!next) return;
    if (next.status === 'inviting' && next.by === 'me') setWaitedFor(next.id);
    if (next.status !== 'playing') return;
    if (sync.current?.id !== next.id) {
      sync.current = { id: next.id, clock: createSync(next) };
      setLine(-1);
      setEnded(false);
    }
    const { clock } = sync.current;
    const fresh = clock.onRejoin(next);
    if (fresh.length) setLine(fresh[fresh.length - 1]);
    setEnded(clock.ended());
    setMode((chosen) => (chosen === 'choose' ? 'together' : chosen));
  }, []);

  const fail = useCallback((error: unknown) => {
    if (error instanceof ApiError && (error.status === 404 || error.status === 410)) {
      over.current = true;
      setGone(true);
    } else setProblem(failureOf(error).message);
  }, []);

  const reload = useCallback(() => {
    if (over.current) return;
    const mine = ++asked.current; // a slow reply to an older request is dropped
    getPremiere(id).then(
      (next) => {
        if (mine !== asked.current) return;
        setView(next);
        setProblem(null);
        apply(next.session);
      },
      (error) => mine === asked.current && fail(error),
    );
  }, [id, apply, fail]);
  usePoll(reload, VIEW_MS);

  const together = mode === 'together';
  const watching = mode !== 'choose';

  const addReactions = useCallback((more: Reaction[]) => {
    setReactions((have) => {
      const fresh = more.filter((r) => have.every((h) => h.id !== r.id));
      return fresh.length ? [...have, ...fresh] : have;
    });
  }, []);

  // Both people's, including any saved while one watched alone.
  usePoll(
    useCallback(() => {
      if (!watching || over.current) return;
      getReactions(id).then(addReactions, fail);
    }, [id, watching, addReactions, fail]),
    REACTIONS_MS,
  );

  const live = session?.status === 'inviting' || session?.status === 'playing' ? session.id : null;
  useForegroundEffect(
    useCallback(() => {
      if (live === null) return;
      return openPremiereStream(id, seen.current, {
        onSession: apply,
        onReaction: (reaction) => {
          seen.current = Math.max(seen.current, reaction.id);
          addReactions([reaction]);
        },
        onRecap: () => setRecapCue((n) => n + 1),
        onEnd: () => {
          setRecapCue((n) => n + 1); // one made after this is not announced
          reload();
        },
      });
    }, [id, live, apply, addReactions, reload]),
  );

  useEffect(() => {
    if (!together || ended) return;
    const timer = setInterval(() => {
      const clock = sync.current?.clock;
      if (!clock) return;
      const fresh = clock.take();
      if (fresh.length) setLine(fresh[fresh.length - 1]);
      if (clock.ended()) setEnded(true);
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [together, ended]);

  useEffect(() => {
    if (!watching || turns) return;
    getLines(id).then((reply) => {
      pace.current = reply.line_seconds * 1000;
      setTurns(reply.turns);
    }, fail);
  }, [id, watching, turns, fail, problem]);

  /** Shows the recap a request brings, unless a later request has already brought one. */
  const showRecap = useCallback(async (request: Promise<Recap>) => {
    const mine = ++recapsAsked.current;
    const next = await request;
    if (mine < recapShown.current) return;
    recapShown.current = mine;
    setRecap(next);
  }, []);

  const finish = useCallback(() => {
    setFinished(true);
    showRecap(markFinished(id)).catch(fail);
  }, [id, fail, showRecap]);

  // The recap card must reach the chat, so a `finished` that did not arrive is sent again,
  // unless the premiere is gone.
  useEffect(() => {
    if (!finished || recap || gone) return;
    const timer = setInterval(() => void showRecap(markFinished(id)).catch(fail), REACTIONS_MS);
    return () => clearInterval(timer);
  }, [id, finished, recap, gone, fail, showRecap]);

  // The recap is recomputed as reactions arrive, and when the other one finishes. It is read
  // only once `finished` has been answered: until the server has saved that, moments come
  // without their reactions, and showing them would end the retry above. `live` is here as
  // the session's last frame closes the stream, perhaps before its cue is heard.
  const saved = recap !== undefined;
  useEffect(() => {
    if (finished && saved) showRecap(getRecap(id)).catch(() => {});
  }, [id, finished, saved, reactions.length, recapCue, live, showRecap]);

  /** An action on the session. A refusal is shown, and the server asked how things stand. */
  const act = (work: () => Promise<Session>) =>
    submit(async () => {
      asked.current++; // a view asked for before this is out of date
      try {
        apply(await work());
      } catch (error) {
        reload();
        throw error;
      }
    });

  const watchTogether = () => act(() => inviteTogether(id));
  const join = () =>
    act(async () => {
      const joined = await joinSession(session!.id);
      setMode('together');
      return joined;
    });
  const watchAlone = () => setMode('solo');

  const react = (turn: Turn, kind: ReactionKind) =>
    submit(async () => {
      try {
        addReactions([await postReaction(id, turn.idx, kind)]);
      } catch (error) {
        if (error instanceof ApiError && error.status === 410) return fail(error);
        throw error;
      }
    });

  const back = () => (router.canGoBack() ? router.back() : router.replace('/chats'));

  if (gone) {
    return (
      <Page>
        <Text>This premiere is no longer available</Text>
        <Button title="Back to chats" onPress={() => router.dismissTo('/chats')} />
      </Page>
    );
  }

  const them = view?.them;
  const theirName = them?.first_name || 'Someone';
  const lapsed = session?.status === 'lapsed' && session.by === 'me' && session.id === waitedFor;
  const solo = <Button title="Watch on your own" onPress={watchAlone} />;
  const invited = session?.status === 'inviting' && session.by === 'them';
  const joinButton = invited && <Button title="Join" disabled={busy} onPress={join} />;

  return (
    <Page>
      {problem && (
        <>
          <ErrorText>{problem}</ErrorText>
          <Button title="Retry" onPress={reload} />
        </>
      )}
      {view && them && (
        <>
          <Heading>
            {view.status === 'ready'
              ? `Your agents went on a date: ${view.title}`
              : `Your agents are still on their date, about ${view.eta_min} min`}
          </Heading>
          <View style={styles.row}>
            <Text>{`With ${theirName}`}</Text>
            {them.is_synthetic && <AiPersonaBadge />}
          </View>
          <ErrorText>{failure?.message}</ErrorText>
        </>
      )}
      {view?.status === 'ready' && !watching && (
        <>
          {lapsed ? (
            <>
              <Text>They're not here right now</Text>
              {solo}
              <Button title="Try again later" onPress={back} />
            </>
          ) : session?.status === 'inviting' ? (
            <>
              <Text>
                {session.by === 'me'
                  ? 'Waiting for them to join'
                  : `${theirName} wants to watch together`}
              </Text>
              {joinButton}
              {solo}
            </>
          ) : (
            <>
              {view.can_watch_together ? (
                <Button title="Watch together" disabled={busy} onPress={watchTogether} />
              ) : (
                <Text>{view.note}</Text>
              )}
              {solo}
            </>
          )}
        </>
      )}
      {watching && them && turns && (
        <>
          {mode === 'solo' && invited && (
            <>
              <Text>{`${theirName} wants to watch together`}</Text>
              {joinButton}
            </>
          )}
          <Text style={styles.intro}>Tap a line to react.</Text>
          <TurnPlayer
            turns={turns}
            stream={together && !ended}
            count={
              together ? (ended ? turns.length : turns.filter((t) => t.idx <= line).length) : undefined
            }
            pace={pace.current}
            otherName={theirName}
            otherIsSynthetic={them.is_synthetic}
            onFinished={finish}
            onPressLine={(turn) => setOpen(open === turn.idx ? null : turn.idx)}
            // Only shown lines have this, so no reaction comes before its line.
            below={(turn) =>
              turn.withheld ? null : (
                <ReactionBar
                  own={turn.speaker === turn.you}
                  reactions={reactions.filter((r) => r.turn_idx === turn.idx)}
                  open={open === turn.idx}
                  busy={busy}
                  onReact={(kind) => void react(turn, kind)}
                />
              )
            }
          />
          {recap && <RecapCard recap={recap} dateId={id} turns={turns} them={them} />}
        </>
      )}
    </Page>
  );
}
