/** The date card, with its style notes to delete. Shown in onboarding and on the profile. */
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { Button, Text, View } from 'react-native';

import { api } from '../api/client';
import type { components } from '../api/schema';
import type { Step } from '../onboarding/flow';
import { unwrap, useSubmit } from '../onboarding/submit';
import { ErrorText, Heading, styles } from '../onboarding/ui';
import { usePoll } from '../realtime/foreground';

type Card = components['schemas']['DateCard'];

const POLL_MS = 3_000;
/** A build takes a minute or so. After this long, another try is offered. */
const SLOW_MS = 180_000;
/** After a delete, how often to ask for the new list before giving the buttons back: 60 s. */
const MAX_POLLS = 20;

const DEALBREAKERS: Record<string, string> = {
  dont_want: "don't want",
  long_term: 'long term',
  figuring_out: 'figuring it out',
};

/** The card, or why there is none: the laptop is writing it, its last try failed, or no reply. */
async function fetchCard(): Promise<Card | 'writing' | 'failed' | 'unreachable'> {
  try {
    const { data, response } = await api.GET('/me/date-card');
    if (data) return data;
    if (response.status === 409) return 'failed';
    return response.status === 404 ? 'writing' : 'unreachable';
  } catch {
    return 'unreachable';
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
  const [slow, setSlow] = useState(false);
  const { busy, failure, submit } = useSubmit(step);
  const since = useRef(Date.now()); // when the wait for a card began
  const [deleting, setDeleting] = useState(false);
  const [late, setLate] = useState(false);
  // Raised by each delete and rebuild, so a poll sent before it cannot bring back what was.
  const generation = useRef(0);
  const locked = useRef(false); // while a delete is being sent
  /** A note being deleted, until a card without it arrives. `gone`: the server took it. */
  const removing = useRef<{ note: string; gone: boolean; polls: number } | null>(null);

  /** No new card is coming, or not soon. The next delete is allowed again. */
  const stopWaiting = useCallback(() => {
    const removed = removing.current;
    if (!removed) return;
    removing.current = null;
    setDeleting(false);
    // Notes are deleted by their place in the server's list, so this one must match it.
    if (removed.gone) {
      setCard((c) => c && { ...c, style_notes: c.style_notes.filter((n) => n !== removed.note) });
    }
  }, []);

  // Polling goes on after the card appears: style notes from the practice date arrive later.
  const poll = useCallback(() => {
    const asked = generation.current;
    if (locked.current) return;
    if (removing.current && ++removing.current.polls > MAX_POLLS) {
      stopWaiting();
      setLate(true);
    }
    void fetchCard().then((next) => {
      if (asked !== generation.current) return;
      if (Date.now() - since.current >= SLOW_MS) setSlow(true);
      if (next === 'unreachable') return;
      setFailed(next === 'failed');
      if (next === 'failed') {
        setLate(false);
        stopWaiting();
      }
      if (typeof next !== 'object') return;
      const removed = removing.current;
      if (removed?.gone && next.style_notes.includes(removed.note)) return;
      removing.current = null;
      setDeleting(false);
      setLate(false);
      setCard(next);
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
    });

  // Notes are deleted by their place in the list, so the next delete waits for the new list.
  async function deleteNote(index: number, note: string) {
    if (locked.current || removing.current) return;
    locked.current = true;
    generation.current += 1;
    setDeleting(true);
    setLate(false);
    let gone = false;
    try {
      const { response } = await api.DELETE('/me/style-notes/{i}', { params: { path: { i: index } } });
      gone = response.ok;
    } catch {
      // It may or may not have happened: the fresh list will tell.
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
            disabled={deleting}
            onPress={() => void deleteNote(index, note)}
          />
        </View>
      ))}
      {deleting && <Text>Updating your card…</Text>}
      {late && <Text>That's taking longer than usual. It will update here when it's ready.</Text>}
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
