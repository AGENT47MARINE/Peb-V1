/** A short date's whole transcript, for the two people in it (spec 5.6). */
import { useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { api } from '../../src/api/client';
import { AiPersonaBadge } from '../../src/components/AiPersonaBadge';
import { ReportButton } from '../../src/components/ReportButton';
import { ApiError, unwrap } from '../../src/onboarding/submit';
import { ErrorText, Page } from '../../src/onboarding/ui';
import type { Turn } from '../../src/realtime/dateStream';

export default function FullDate() {
  const { id, name, synthetic } = useLocalSearchParams<{
    id: string;
    name?: string;
    synthetic?: string;
  }>();
  const [turns, setTurns] = useState<Turn[]>();
  const [error, setError] = useState('');

  const load = useCallback(() => {
    setError('');
    api
      .GET('/dates/{date_id}/turns', { params: { path: { date_id: Number(id) } } })
      .then(unwrap)
      .then(setTurns, (failed) =>
        setError(failed instanceof ApiError ? failed.failure.message : "Can't reach the server"),
      );
  }, [id]);
  useEffect(load, [load]);

  return (
    <Page>
      <Text style={styles.label}>AI-generated from your agents' date</Text>
      {error !== '' && (
        <>
          <ErrorText>{error}</ErrorText>
          <Button title="Retry" onPress={load} />
        </>
      )}
      {turns?.map((turn) => {
        const own = turn.speaker === turn.you;
        return (
          <View key={turn.id} testID={`line-${turn.id}`} style={[styles.line, own ? styles.own : styles.other]}>
            <Text style={styles.speaker}>
              {own ? 'Your agent' : name ? `${name}'s agent` : 'Their agent'}
            </Text>
            {!own && !!synthetic && <AiPersonaBadge />}
            <Text style={styles.text}>{turn.text}</Text>
            {turn.flagged && <Text style={styles.flag}>not confirmed: ask them</Text>}
            <ReportButton targetKind="turn" targetId={turn.id} />
          </View>
        );
      })}
    </Page>
  );
}

// No percentage widths: the app renders no "%" anywhere near a person.
const styles = StyleSheet.create({
  label: { color: '#4527a0', fontSize: 12 },
  line: { borderRadius: 12, gap: 4, padding: 12 },
  own: { backgroundColor: '#e3f2fd', marginLeft: 40 },
  other: { backgroundColor: '#f1f1f1', marginRight: 40 },
  speaker: { fontSize: 12, fontWeight: '600' },
  text: { fontSize: 16, lineHeight: 22 },
  flag: { color: '#8a5a00', fontSize: 12 },
});
