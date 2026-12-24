/** Reporting an AI-written line, or a person. The reason is picked, never typed. */
import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { sendReport, type ReportKind } from '../api/drop';
import { useSubmit } from '../onboarding/submit';
import { Chip, ErrorText, styles } from '../onboarding/ui';

const SHARED = ['Rude or unsafe', 'Shares private details', 'Something else'];
const LINE_REASONS = ['Made something up', ...SHARED];
const PERSON_REASONS = ['Fake profile', ...SHARED];

type Props = { targetKind: ReportKind; targetId: number; label?: string };

export function ReportButton({ targetKind, targetId, label = 'Report this AI message' }: Props) {
  const [stage, setStage] = useState<'closed' | 'choosing' | 'sent'>('closed');
  const { busy, failure, submit } = useSubmit();

  if (stage === 'sent') {
    return (
      <Text accessibilityLiveRegion="polite" style={local.link}>
        Reported. Thank you.
      </Text>
    );
  }

  const report = (reason: string) =>
    submit(async () => {
      await sendReport(targetKind, targetId, reason);
      setStage('sent');
    });

  return (
    <View style={styles.field}>
      <Pressable
        accessibilityRole="button"
        style={styles.touch}
        onPress={() => setStage(stage === 'closed' ? 'choosing' : 'closed')}>
        <Text style={local.link}>{label}</Text>
      </Pressable>
      {stage === 'choosing' && (
        <View style={styles.row}>
          {(targetKind === 'user' ? PERSON_REASONS : LINE_REASONS).map((reason) => (
            <Chip key={reason} label={reason} disabled={busy} onPress={() => void report(reason)} />
          ))}
        </View>
      )}
      <ErrorText>{failure?.message}</ErrorText>
    </View>
  );
}

const local = StyleSheet.create({
  link: { color: '#666', fontSize: 12, textDecorationLine: 'underline' },
});
