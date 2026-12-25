/** The date card, with its style notes to delete. Shown in onboarding and on the profile. */
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { Button, Text, View } from 'react-native';

import { api } from '../api/client';
import type { components } from '../api/schema';
import type { Step } from '../onboarding/flow';
import { ApiError, failureOf, unwrap, useSubmit } from '../onboarding/submit';
import { ErrorText, Heading, styles } from '../onboarding/ui';
import { usePoll } from '../realtime/foreground';

type Card = components['schemas']['DateCard'];

const POLL_MS = 3_000;
/** A build takes a minute or so. After this long, another try is offered. */
const SLOW_MS = 180_000;
/** After a delete, how often to ask for the new list before saying that it is late: 60 s. */
const MAX_POLLS = 20;

const DEALBREAKERS: Record<string, string> = {
  dont_want: "don't want",
  long_term: 'long term',
  figuring_out: 'figuring it out',
};

/**
 * The card, or why there is none: the laptop is writing it, its last try failed, or the
 * request did not work, with what to say about that.
 */
async function fetchCard(): Promise<{ card: Card } | { problem: string } | 'writing' | 'failed'> {
  try {
    const { data, error, response } = await api.GET('/me/date-card');
    if (data) return { card: data };
    if (response.status === 409) return 'failed';
    if (response.status === 404) return 'writing';
    throw new ApiError(response.status, error);
  } catch (error) {
    return { problem: failureOf(error).message };
  }
}

export const requestBuild = async () =>
  void unwrap(await api.POST('/me/date-card/build', { body: { provisional: false } }));

export const WRITING = 'Your date card is being written. This can take a minute.';

type Props = {
  /** The onboarding step this is shown on, if any (see `useSubmit`). */
  step?: Step;
  /** Shown under the card. */
  children?: ReactNode;
};

export function DateCardView({ step, children }: Props) {
  const [card, setCard] = useState<Card>();
  const [failed, setFailed] = useState(false);
  const [problem, setProblem] = useState<string | null>(null); // why the card could not be fetched
  const [slow, setSlow] = useState(false);
  const { busy, failure, submit } = useSubmit(step);
  const since = useRef(Date.now()); // when the wait for a card began
  const [blocked, setBlocked] = useState(false); // the list may not be the server's: no Delete
  const [updating, setUpdating] = useState(false);
  const [late, setLate] = useState(false);
  const [refused, setRefused] = useState<string | null>(null); // why the last delete was
  // Raised by each delete and rebuild, so a poll sent before it cannot bring back what was.
  const generation = useRef(0);
  const locked = useRef(false); // while a delete is being sent
  /** The last delete, until its new list is on screen. `gone`: the server said it took it. */
  const removing = useRef<{ note: string; gone: boolean; polls: number } | null>(null);

  /**
   * No new card is coming, or not soon. A note the server took leaves the screen, but Delete
   * stays off: notes are deleted by their place in the server's list, which it may have
   * rewritten meanwhile, so only a fetched card brings it back.
   */
  const stopWaiting = useCallback(() => {
    setUpdating(false);
    const removed = removing.current;
    if (!removed?.gone) return;
    removed.gone = false; // from here any card will do, even one that has the note again
    setCard((c) => c && { ...c, style_notes: c.style_notes.filter((n) => n !== removed.note) });
  }, []);

  // Polling goes on after the card appears: style notes from the practice date arrive later.
  const poll = useCallback(() => {
    const asked = generation.current;
    if (locked.current) return;
    if (removing.current && ++removing.current.polls === MAX_POLLS + 1) {
      stopWaiting();
      setLate(true);
    }
    void fetchCard().then((next) => {
      if (asked !== generation.current) return;
      if (Date.now() - since.current >= SLOW_MS) setSlow(true);
      if (typeof next === 'object' && 'problem' in next) return setProblem(next.problem);
      setProblem(null);
      setFailed(next === 'failed');
      if (next === 'failed') stopWaiting();
      if (typeof next !== 'object') return;
      const removed = removing.current;
      if (removed?.gone && next.card.style_notes.includes(removed.note)) return;
      removing.current = null;
      setBlocked(false);
      setUpdating(false);
      setLate(false);
      setCard(next.card);
    });
  }, [stopWaiting]);
  usePoll(poll, POLL_MS); // only while the screen is in front

  const rebuild = () =>
    submit(async () => {
      await requestBuild();
      generation.current += 1;
      since.current = Date.now();
      setSlow(false);
      setFailed(false);
      setLate(false);
      if (removing.current) {
        removing.current.polls = 0; // the wait for a list starts over
        setUpdating(true);
      }
    });

  // Notes are deleted by their place in the list, so the next delete waits for the new list.
  async function deleteNote(index: number, note: string) {
    if (locked.current || removing.current) return;
    locked.current = true;
    generation.current += 1;
    setBlocked(true);
    setUpdating(true);
    setLate(false);
    setRefused(null);
    let gone = false;
    try {
      unwrap(await api.DELETE('/me/style-notes/{i}', { params: { path: { i: index } } }));
      gone = true;
    } catch (error) {
      // With no reply it may or may not have happened: the fresh list will tell.
      if (error instanceof ApiError) setRefused(error.failure.message);
    }
    removing.current = { note, gone, polls: 0 };
    locked.current = false;
    poll();
  }

  const again = (
    <>
      <ErrorText>{failure?.message}</ErrorText>
      <Button title="Try again" disabled={busy} onPress={rebuild} />
    </>
  );

  if (!card && problem) {
    return (
      <>
        <ErrorText>{problem}</ErrorText>
        <Button title="Try again" onPress={poll} />
      </>
    );
  }
  if (!card) {
    return (
      <>
        {failed ? <ErrorText>We couldn't write your date card.</ErrorText> : <Text>{WRITING}</Text>}
        {(failed || slow) && again}
      </>
    );
  }

  return (
    <>
      {/* The server also rebuilds the card by itself, so the one on screen stays. */}
      {failed && (
        <>
          <ErrorText>We couldn't update your date card.</ErrorText>
          {again}
        </>
      )}
      <Section title="You">{[`${card.first_name} · ${card.age_band} · ${card.region}`]}</Section>
      <Section title="Interests">{card.interests}</Section>
      <Section title="Prompts">{card.prompts.map((p) => `${p.question}: ${p.answer}`)}</Section>
      <Section title="This or that">
        {card.quickfire.map(({ left, right, choice }) =>
          choice === 'left' ? `prefers ${left} over ${right}` : `prefers ${right} over ${left}`,
        )}
      </Section>
      <Section title="Pet peeves">{card.pet_peeves}</Section>
      <Section title="Hot takes">{card.hot_takes}</Section>
      <Section title="Dealbreakers">
        {Object.entries(card.dealbreakers).map(
          ([name, value]) => `${name}: ${DEALBREAKERS[String(value)] ?? value}`,
        )}
      </Section>
      <Section title="May talk about">
        {Object.entries(card.topics).map(([name, line]) => `${name.replace('_', ' ')}: ${line}`)}
      </Section>
      <Section title="How you come across">{card.style_summary ? [card.style_summary] : []}</Section>
      <Heading>Style notes</Heading>
      {card.style_notes.length === 0 && <Text>None yet.</Text>}
      {card.style_notes.map((note, index) => (
        <View key={note} style={styles.field}>
          <Text>{note}</Text>
          <Button
            testID={`delete-note-${index}`}
            title="Delete"
            accessibilityLabel={`Delete note: ${note}`}
            disabled={blocked}
            onPress={() => void deleteNote(index, note)}
          />
        </View>
      ))}
      <ErrorText>{refused}</ErrorText>
      {/* Only where the card is waited for: otherwise the one on screen will do. */}
      {blocked && <ErrorText>{problem}</ErrorText>}
      {updating && <Text>Updating your card…</Text>}
      {late && !failed && (
        <>
          <Text>That's taking longer than usual. It will update here when it's ready.</Text>
          <Button title="Check again" onPress={poll} />
        </>
      )}
      {children}
    </>
  );
}

function Section({ title, children }: { title: string; children: string[] }) {
  if (children.length === 0) return null;
  return (
    <View style={styles.field}>
      <Heading>{title}</Heading>
      {children.map((line, i) => (
        <Text key={i}>{line}</Text>
      ))}
    </View>
  );
}
