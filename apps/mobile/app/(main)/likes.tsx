import { Button, Text } from 'react-native';

import { actOnLiker, getLikes } from '../../src/api/drop';
import { useRemote } from '../../src/api/useRemote';
import { PlainCard } from '../../src/components/PlainCard';
import { ErrorText, Page } from '../../src/onboarding/ui';

export default function LikesYou() {
  const { data, problem, reload, act, busy, failure } = useRemote(getLikes, actOnLiker);

  return (
    <Page>
      {problem && (
        <>
          <ErrorText>{problem}</ErrorText>
          <Button title="Retry" onPress={reload} />
        </>
      )}
      <ErrorText>{failure?.message}</ErrorText>
      {!data && !problem && <Text>Loading…</Text>}
      {data?.length === 0 && <Text>No likes yet.</Text>}
      {data?.map((card) => (
        <PlainCard
          key={card.person.user_id}
          card={card}
          busy={busy}
          onAction={(action) => void act(card.person.user_id, action)}
          onBlocked={reload}
        />
      ))}
    </Page>
  );
}
