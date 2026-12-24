import { Button, Text, View } from 'react-native';

import type { Action, Card } from '../api/drop';
import { styles } from '../onboarding/ui';
import { PersonHeader } from './PersonHeader';
import { ProfileSafety } from './ProfileSafety';
import { card as frame } from './TrailerCard';

type Props = {
  card: Card;
  busy: boolean;
  /** Left out where there is no drop item to act on. */
  onAction?(action: Action): void;
  onBlocked?(): void;
};

/** A profile with no date behind it. The like button's words are the server's. */
export function PlainCard({ card, busy, onAction, onBlocked = () => {} }: Props) {
  const { person, like_label } = card;
  return (
    <View style={frame.box}>
      <PersonHeader person={person} />
      {person.prompts.map((prompt, i) => (
        <View key={i}>
          <Text style={styles.heading}>{prompt.question}</Text>
          <Text>{prompt.answer}</Text>
        </View>
      ))}
      <View style={styles.row}>
        {person.interests.map((interest) => (
          <Text key={interest} style={styles.chip}>
            {interest}
          </Text>
        ))}
      </View>
      {card.agent_on_date && <Text>Your agents are on a date. A trailer is coming.</Text>}
      {onAction && (
        <View style={styles.row}>
          {!card.agent_on_date && (
            <Button title={like_label} disabled={busy} onPress={() => onAction('like')} />
          )}
          <Button title="Pass" color="#666" disabled={busy} onPress={() => onAction('pass')} />
        </View>
      )}
      <ProfileSafety person={person} onBlocked={onBlocked} />
    </View>
  );
}
