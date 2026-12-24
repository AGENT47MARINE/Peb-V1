/** Reporting an AI-written line, or a person. The reason is picked, never typed. */
import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { sendReport, type ReportKind } from '../api/drop';
import { useSubmit } from '../onboarding/submit';
import { Chip, ErrorText, styles } from '../onboarding/ui';

const REASONS = ['Made something up', 'Rude or unsafe', 'Shares private details', 'Something else'];

type Props = {
  targetKind: ReportKind;
  targetId: number;
  label?: string;
  reasons?: string[];
};

export function ReportButton(props: Props) {
  const { targetKind, targetId, label = 'Report this AI message', reasons = REASONS } = props;
  const [stage, setStage] = useState<'closed' | 'choosing' | 'sent'>('closed');
  const { busy, failure, submit } = useSubmit('consents');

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
        hitSlop={8}
        onPress={() => setStage(stage === 'closed' ? 'choosing' : 'closed')}>
        <Text style={local.link}>{label}</Text>
      </Pressable>
      {stage === 'choosing' && (
        <View style={styles.row}>
          {reasons.map((reason) => (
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
