import { router, type Href } from 'expo-router';
import { Pressable, StyleSheet, Text } from 'react-native';

import { Page } from '../../src/onboarding/ui';
import { feedStore } from '../../src/realtime/feed';

/** What each event says, and where tapping it goes. Kinds are pebblin_core/activity.py's. */
const EVENTS: Record<string, [text: string, to?: Href]> = {
  drop_ready: ['Your drop is ready', '/drop'],
  trailer_ready: ['Trailer ready', '/drop'],
  liked_you: ['Someone likes you', '/likes'],
  agent_wants_to_meet: ["Someone's agent wants to meet yours", '/likes'],
  chat_opened: ['A chat opened'],
  message: ['New message'],
  premiere_ready: ['Your premiere is ready'],
  watch_invite: ["You're invited to watch together"],
  watch_missed: ['You missed an invite to watch together'],
  tags_ready: ['Your photo tags are ready', '/profile'],
};

export default function ActivityFeed() {
  const events = feedStore((state) => state.events);

  return (
    <Page>
      {events.length === 0 && <Text>Nothing yet.</Text>}
      {events.map(({ id, kind }) => {
        if (!Object.hasOwn(EVENTS, kind)) return null;
        const [text, to] = EVENTS[kind];
        return (
          <Pressable
            key={id}
            testID="activity"
            accessibilityRole="button"
            accessibilityLabel={text}
            style={styles.event}
            onPress={() => to && router.navigate(to)}>
            <Text>{text}</Text>
          </Pressable>
        );
      })}
    </Page>
  );
}

const styles = StyleSheet.create({
  event: { borderColor: '#ccc', borderRadius: 12, borderWidth: 1, padding: 16 },
});
