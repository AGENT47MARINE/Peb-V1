import { router, type Href } from 'expo-router';
import { Button, Pressable, StyleSheet, Text } from 'react-native';

import { ErrorText, Page } from '../../src/onboarding/ui';
import { feedStore, loadHistory } from '../../src/realtime/feed';

type To = (payload: Record<string, unknown>) => Href | undefined;

const tab = (href: Href): To => () => href;
const chat: To = ({ chat_id }) =>
  typeof chat_id === 'number' ? { pathname: '/chat/[id]', params: { id: chat_id } } : undefined;
const premiere: To = ({ date_id }) =>
  typeof date_id === 'number' ? { pathname: '/premiere/[id]', params: { id: date_id } } : undefined;

/** What each event says, and where tapping it goes. Kinds are pebblin_core/activity.py's. */
const EVENTS: Record<string, [text: string, to?: To]> = {
  drop_ready: ['Your drop is ready', tab('/drop')],
  trailer_ready: ['Trailer ready', tab('/drop')],
  liked_you: ['Someone likes you', tab('/likes')],
  agent_wants_to_meet: ["Someone's agent wants to meet yours", tab('/likes')],
  chat_opened: ['A chat opened', chat],
  message: ['New message', chat],
  premiere_ready: ['Your premiere is ready', premiere],
  watch_invite: ["You're invited to watch together", premiere],
  watch_missed: ['You missed an invite to watch together', premiere],
  tags_ready: ['Your photo tags are ready', tab({ pathname: '/profile', params: { tags: 'show' } })],
};

export default function ActivityFeed() {
  const { events, history } = feedStore();

  return (
    <Page>
      {history === 'failed' && (
        <>
          <ErrorText>Can't load your activity</ErrorText>
          <Button title="Retry" onPress={() => void loadHistory()} />
        </>
      )}
      {events.length === 0 && history === 'loading' && <Text>Loading…</Text>}
      {events.length === 0 && history === 'loaded' && <Text>Nothing yet.</Text>}
      {events.map(({ id, kind, payload }) => {
        if (!Object.hasOwn(EVENTS, kind)) return null;
        const [text, to] = EVENTS[kind];
        return (
          <Pressable
            key={id}
            testID="activity"
            accessibilityRole="button"
            accessibilityLabel={text}
            style={styles.event}
            onPress={() => {
              const href = to?.(payload ?? {});
              if (href) router.navigate(href);
            }}>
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
