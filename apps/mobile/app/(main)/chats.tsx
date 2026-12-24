import { router } from 'expo-router';
import { useEffect } from 'react';
import { Button, Pressable, Text, View } from 'react-native';

import { getChats, type Other } from '../../src/api/chat';
import type { Person } from '../../src/api/drop';
import { useRemote } from '../../src/api/useRemote';
import { PersonHeader } from '../../src/components/PersonHeader';
import { ReportButton } from '../../src/components/ReportButton';
import { card } from '../../src/components/TrailerCard';
import { ErrorText, Page } from '../../src/onboarding/ui';
import { onActivity } from '../../src/realtime/events';

const person = ({ id, ...other }: Other): Person => ({
  ...other,
  user_id: id,
  age: null,
  distance_band: null,
  prompts: [],
  interests: [],
});

export default function Chats() {
  const { data, offline, reload } = useRemote(getChats);
  useEffect(() => onActivity(reload), [reload]);

  return (
    <Page>
      {offline && (
        <>
          <ErrorText>Can't reach the server</ErrorText>
          <Button title="Retry" onPress={reload} />
        </>
      )}
      {data?.length === 0 && <Text>No chats yet.</Text>}
      {data?.map(({ chat_id, other, last_message }) => (
        // The report link sits beside the row: inside it, a screen reader could not reach it.
        <View key={chat_id} style={card.box}>
          <Pressable
            accessibilityRole="button"
            onPress={() => router.push({ pathname: '/chat/[id]', params: { id: chat_id } })}>
            <PersonHeader person={person(other)} />
            {last_message && (
              <Text numberOfLines={1}>
                {last_message.sender === 'me' ? `You: ${last_message.body}` : last_message.body}
              </Text>
            )}
          </Pressable>
          {last_message?.is_ai && (
            <ReportButton
              key={last_message.id}
              targetKind="persona_reply"
              targetId={last_message.id}
            />
          )}
        </View>
      ))}
    </Page>
  );
}
