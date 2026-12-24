import { router } from 'expo-router';
import { Button, StyleSheet, Text, View } from 'react-native';

import type { Action, DropItem } from '../api/drop';
import { Heading, styles } from '../onboarding/ui';
import { PersonHeader } from './PersonHeader';
import { ReportButton } from './ReportButton';

type Props = {
  item: DropItem & { kind: 'trailer' };
  busy: boolean;
  onAction(action: Action): void;
};

/** A short date's trailer. It shows words only: no score or rating of anyone. */
export function TrailerCard({ item, busy, onAction }: Props) {
  const { person, trailer } = item;
  const readFull = () =>
    router.push({
      pathname: '/date/[id]',
      params: {
        id: trailer.date_id,
        name: person.first_name,
        synthetic: person.is_synthetic ? 'yes' : '',
      },
    });

  return (
    <View style={card.box}>
      <Text style={card.ready}>Trailer ready</Text>
      <PersonHeader person={person} />
      <Text style={card.label}>{trailer.label}</Text>
      {trailer.best_lines.map((line, i) => (
        <Text key={i} style={card.line}>{`${line.speaker_name}: ${line.text}`}</Text>
      ))}
      <Heading>Why you might click</Heading>
      <Text>{trailer.why_click}</Text>
      {trailer.worth_knowing !== null && (
        <>
          <Heading>Worth knowing</Heading>
          <Text>{trailer.worth_knowing}</Text>
        </>
      )}
      <Heading>Icebreaker</Heading>
      <Text>{trailer.icebreaker}</Text>
      <Button title="Read the full date" onPress={readFull} />
      <View style={styles.row}>
        <Button title="Interested" disabled={busy} onPress={() => onAction('interested')} />
        <Button title="Pass" color="#666" disabled={busy} onPress={() => onAction('pass')} />
      </View>
      <ReportButton targetKind="trailer" targetId={trailer.trailer_id} />
    </View>
  );
}

export const card = StyleSheet.create({
  box: { borderColor: '#ccc', borderRadius: 12, borderWidth: 1, gap: 8, padding: 16 },
  ready: { color: '#4527a0', fontWeight: '700' },
  label: { color: '#4527a0', fontSize: 12 },
  line: { backgroundColor: '#f1f1f1', borderRadius: 8, fontSize: 16, padding: 10 },
});
