/** The date card, with its style notes to delete. Shown in onboarding and on the profile. */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Text, View } from 'react-native';

import { api } from '../api/client';
import type { components } from '../api/schema';
import { Heading, styles } from '../onboarding/ui';
import { usePoll } from '../realtime/foreground';

type Card = components['schemas']['DateCard'];

const POLL_MS = 3_000;

const DEALBREAKERS: Record<string, string> = {
  dont_want: "don't want",
  long_term: 'long term',
  figuring_out: 'figuring it out',
};

/** The card, or undefined while the laptop is still writing it. */
async function fetchCard(): Promise<Card | undefined> {
  try {
    return (await api.GET('/me/date-card')).data;
  } catch {
    return undefined;
  }
}

type Props = {
  /** Shown until the card arrives. */
  waiting: ReactNode;
  /** Shown under the card. */
  children?: ReactNode;
};

export function DateCardView({ waiting, children }: Props) {
  const [card, setCard] = useState<Card>();
  const [deleting, setDeleting] = useState(false);
  // Raised by each delete, so a poll sent before it cannot bring the old list back.
  const generation = useRef(0);
  const mounted = useRef(true);
  const locked = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => void (mounted.current = false);
  }, []);

  // Polling goes on after the card appears: style notes from the practice date arrive later.
  usePoll(
    useCallback(() => {
      const asked = generation.current;
      if (locked.current) return;
      void fetchCard().then((next) => {
        if (next && asked === generation.current) setCard(next);
      });
    }, []),
    POLL_MS,
  );

  // Notes are deleted by their place in the list, so the next delete waits for the new list.
  async function deleteNote(index: number, note: string) {
    if (locked.current) return;
    locked.current = true;
    generation.current += 1;
    setDeleting(true);
    let gone = false;
    try {
      const { response } = await api.DELETE('/me/style-notes/{i}', { params: { path: { i: index } } });
      gone = response.ok;
    } catch {
      // It may or may not have happened: the fresh list will tell.
    }
    while (mounted.current) {
      const next = await fetchCard();
      if (next && !(gone && next.style_notes.includes(note))) {
        setCard(next);
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
    locked.current = false;
    setDeleting(false);
  }

  if (!card) return <>{waiting}</>;

  return (
    <>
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
