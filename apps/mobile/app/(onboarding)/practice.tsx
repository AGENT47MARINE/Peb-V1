import { router, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Button, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { api } from '../../src/api/client';
import type { components } from '../../src/api/schema';
import { AiPersonaBadge } from '../../src/components/AiPersonaBadge';
import { Avatar } from '../../src/components/Avatar';
import { TurnPlayer } from '../../src/components/TurnPlayer';
import { useBank } from '../../src/onboarding/bank';
import { goNext, loadMe, runningPractice, type PracticeDate as Practising } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Chip, ErrorText, Heading, Page, styles } from '../../src/onboarding/ui';
import { useDateStream, type Turn } from '../../src/realtime/dateStream';

type Persona = components['schemas']['Persona'];
type Reason = components['schemas']['Correction']['reason'];

// Chips only: there is no text input on this screen, so nothing can be slipped to an agent.
const REASONS: [Reason, string][] = [
  ['too_formal', 'too formal'],
  ['too_keen', 'too keen'],
  ['too_jokey', 'too jokey'],
  ['never_bring_up', "I'd never bring that up"],
  ['wrong_fact', 'wrong fact'],
];

export default function Practice() {
  const [date, setDate] = useState<Practising>();
  const { redo } = useLocalSearchParams(); // opened from the profile, so it can be left
  const personas = useBank(() => api.GET('/practice/personas'));
  const found = useBank(async () => {
    const { me, state } = await loadMe();
    return { data: { running: runningPractice(me, state) } };
  });
  useEffect(() => {
    if (!redo && found.data?.running) setDate(found.data.running);
  }, [redo, found.data]);
  // A redo is not onboarding: a refusal is shown, not routed.
  const { busy, failure, submit } = useSubmit(redo ? undefined : 'practice');

  if (date) {
    return <PracticeDate dateId={date.id} persona={date.persona} onRetry={() => setDate(undefined)} />;
  }

  const start = (persona: Persona) =>
    submit(async () => {
      const { date_id } = unwrap(await api.POST('/practice', { body: { persona_id: persona.id } }));
      setDate({ id: date_id, persona });
    });

  // Not before it is known that none is running: a second one could be started.
  if (!redo && !found.data) return <Page>{found.failed ?? <Text>Loading…</Text>}</Page>;

  return (
    <Page intro="Watch your agent on a date with an AI persona, then say where it didn't sound like you.">
      {personas.data?.map((persona) => (
        <Pressable
          key={persona.id}
          accessibilityRole="button"
          accessibilityState={{ disabled: busy }}
          disabled={busy}
          style={local.card}
          onPress={() => void start(persona)}>
          <Avatar seed={persona.avatar_seed ?? String(persona.id)} />
          <View style={local.about}>
            <Text style={styles.heading}>{`Start with ${persona.first_name}`}</Text>
            <Text>{`${persona.age} · ${persona.distance_band}`}</Text>
            {persona.is_synthetic && <AiPersonaBadge />}
          </View>
        </Pressable>
      ))}
      {personas.data?.length === 0 && (
        <Text>No AI persona suits your preferences yet. Ask the owner to add some.</Text>
      )}
      {personas.failed}
      <ErrorText>{failure?.message}</ErrorText>
      {redo && <Button title="Back to profile" onPress={() => router.back()} />}
    </Page>
  );
}

type DateProps = { dateId: number; persona: Practising['persona']; onRetry(): void };

function PracticeDate({ dateId, persona, onRetry }: DateProps) {
  const { turns, status } = useDateStream(dateId);
  const [finished, setFinished] = useState(false);
  const [selected, setSelected] = useState<Turn>();
  const [noted, setNoted] = useState('');
  const { busy, failure, submit } = useSubmit('practice');
  const onFinished = useCallback(() => setFinished(true), []);
  const broken = status !== null && status !== 'done';

  const correct = (turn: Turn, reason: Reason) =>
    submit(async () => {
      unwrap(
        await api.POST('/practice/{date_id}/corrections', {
          params: { path: { date_id: dateId } },
          body: [{ turn_idx: turn.idx, reason }],
        }),
      );
      setSelected(undefined);
      setNoted('Noted. It will shape your style notes.');
    });

  return (
    <View style={local.screen}>
      <ScrollView contentContainerStyle={styles.page}>
        <Text>Long-press your agent's line if it doesn't sound like you.</Text>
        {turns.length === 0 && status === null && <Text>Getting your date ready. This can take a minute.</Text>}
        <TurnPlayer
          turns={turns}
          stream={status === null}
          otherName={persona.first_name}
          otherIsSynthetic={persona.is_synthetic}
          onLongPressOwnLine={(turn) => {
            setNoted('');
            setSelected(turn);
          }}
          onFinished={onFinished}
        />
      </ScrollView>
      <View style={local.panel}>
        {selected && (
          <>
            <Heading>That's not me</Heading>
            <Text numberOfLines={2}>{selected.text}</Text>
            <View style={styles.row}>
              {REASONS.map(([reason, label]) => (
                <Chip key={reason} label={label} disabled={busy} onPress={() => correct(selected, reason)} />
              ))}
            </View>
            <Button title="Cancel" onPress={() => setSelected(undefined)} />
          </>
        )}
        {noted ? <Text accessibilityLiveRegion="polite">{noted}</Text> : null}
        <ErrorText>{failure?.message}</ErrorText>
        {broken && (
          <>
            <ErrorText>That date didn't finish.</ErrorText>
            <Button title="Try again" onPress={onRetry} />
          </>
        )}
        {status === 'done' && finished && (
          <Button title="Continue" disabled={busy} onPress={() => submit(() => goNext('practice'))} />
        )}
      </View>
    </View>
  );
}

const local = StyleSheet.create({
  screen: { flex: 1 },
  panel: { gap: 8, padding: 16 },
  card: { alignItems: 'center', borderColor: '#ccc', borderRadius: 12, borderWidth: 1, flexDirection: 'row', gap: 12, padding: 12 },
  about: { flex: 1, gap: 4 },
});
