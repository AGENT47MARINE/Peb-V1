/** Who a card is about: face, name, age, distance, and the badge of an AI persona. */
import { Image, StyleSheet, Text, View } from 'react-native';

import { API_URL } from '../api/client';
import type { Person } from '../api/drop';
import { authStore } from '../auth/store';
import { styles } from '../onboarding/ui';
import { AiPersonaBadge } from './AiPersonaBadge';
import { Avatar } from './Avatar';

const FACE = 72;

/** A chat knows no age or distance. */
type Props = {
  person: Omit<Person, 'age' | 'distance_band' | 'prompts' | 'interests'> &
    Partial<Pick<Person, 'age' | 'distance_band'>>;
};

export function PersonHeader({ person }: Props) {
  const token = authStore((state) => state.token);
  return (
    <View style={local.header}>
      {person.photo_url ? (
        <Image
          accessibilityLabel={`Photo of ${person.first_name}`}
          style={local.photo}
          // Photos are served only to those allowed to see them.
          source={{ uri: API_URL + person.photo_url, headers: { Authorization: `Bearer ${token}` } }}
        />
      ) : (
        <Avatar seed={person.avatar_seed ?? String(person.user_id)} size={FACE} />
      )}
      <View style={local.about}>
        <Text style={styles.heading}>{person.first_name}</Text>
        {person.age !== undefined && <Text>{`${person.age} · ${person.distance_band}`}</Text>}
        {person.is_synthetic && <AiPersonaBadge />}
      </View>
    </View>
  );
}

const local = StyleSheet.create({
  header: { alignItems: 'center', flexDirection: 'row', gap: 12 },
  photo: { borderRadius: FACE / 2, height: FACE, width: FACE },
  about: { flex: 1, gap: 4 },
});
