import { Button, Text } from 'react-native';

import { getLikes } from '../../src/api/drop';
import { useRemote } from '../../src/api/useRemote';
import { PlainCard } from '../../src/components/PlainCard';
import { ErrorText, Page } from '../../src/onboarding/ui';

export default function LikesYou() {
  const { data, offline, reload, act, busy, failure } = useRemote(getLikes);

  return (
    <Page>
      {offline && (
        <>
          <ErrorText>Can't reach the server</ErrorText>
          <Button title="Retry" onPress={reload} />
        </>
      )}
      <ErrorText>{failure?.message}</ErrorText>
      {data?.length === 0 && <Text>No likes yet.</Text>}
      {data?.map((card) => {
        const { item_id } = card;
        return (
          <PlainCard
            key={card.person.user_id}
            card={card}
            busy={busy}
            onAction={item_id == null ? undefined : (action) => void act(item_id, action)}
          />
        );
      })}
    </Page>
  );
}
