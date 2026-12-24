import { Button, Text } from 'react-native';

import { getDrop, type DropItem } from '../../src/api/drop';
import { useRemote } from '../../src/api/useRemote';
import { PlainCard } from '../../src/components/PlainCard';
import { TrailerCard } from '../../src/components/TrailerCard';
import { ErrorText, Page } from '../../src/onboarding/ui';

// Otherwise the server's order stands: newest first.
const readyFirst = (a: DropItem, b: DropItem) => Number(b.trailer_ready) - Number(a.trailer_ready);

export default function Drop() {
  const { data, offline, reload, act, busy, failure } = useRemote(getDrop);

  return (
    <Page>
      {offline && (
        <>
          <ErrorText>Can't reach the server</ErrorText>
          <Button title="Retry" onPress={reload} />
        </>
      )}
      <ErrorText>{failure?.message}</ErrorText>
      {!data && !offline && <Text>Loading your drop…</Text>}
      {data?.items.length === 0 && data.empty_reason === null && data.preparing_eta_min === null && (
        <Text>Nothing to show right now. Check back later.</Text>
      )}
      {data?.preparing_eta_min != null && (
        <Text>{`Your first drop is being prepared, about ${data.preparing_eta_min} min`}</Text>
      )}
      {data?.empty_reason != null && <Text>{data.empty_reason}</Text>}
      {[...(data?.items ?? [])].sort(readyFirst).map((item) =>
        item.kind === 'trailer' ? (
          <TrailerCard
            key={item.item_id}
            item={item}
            busy={busy}
            onAction={(action) => void act(item.item_id, action)}
            onBlocked={reload}
          />
        ) : (
          <PlainCard
            key={item.item_id}
            card={item}
            busy={busy}
            onAction={(action) => void act(item.item_id, action)}
            onBlocked={reload}
          />
        ),
      )}
    </Page>
  );
}
