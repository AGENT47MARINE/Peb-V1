/** Report and block, on every profile (spec 5.7). Unmatching belongs to the chat. */
import { Alert, Pressable, StyleSheet, Text, View } from 'react-native';

import { blockUser, type Person } from '../api/drop';
import { useSubmit } from '../onboarding/submit';
import { ErrorText, styles } from '../onboarding/ui';
import { ReportButton } from './ReportButton';

type Props = {
  person: Person;
  /** The person is blocked: their card should go. */
  onBlocked(): void;
};

export function ProfileSafety({ person, onBlocked }: Props) {
  const { busy, failure, submit } = useSubmit();

  const block = () =>
    submit(async () => {
      await blockUser(person.user_id);
      onBlocked();
    });

  const ask = () =>
    Alert.alert(
      `Block ${person.first_name || 'this person'}?`,
      "You won't see each other again. This can't be undone.",
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Block', style: 'destructive', onPress: () => void block() },
      ],
    );

  return (
    <View style={styles.field}>
      <ReportButton targetKind="user" targetId={person.user_id} label="Report profile" />
      <Pressable accessibilityRole="button" disabled={busy} style={styles.touch} onPress={ask}>
        <Text style={local.link}>Block</Text>
      </Pressable>
      <ErrorText>{failure?.message}</ErrorText>
    </View>
  );
}

const local = StyleSheet.create({
  link: { color: '#b00020', fontSize: 12, textDecorationLine: 'underline' },
});
