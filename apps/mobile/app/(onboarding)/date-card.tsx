import { router } from 'expo-router';
import { useEffect } from 'react';
import { Button, Text } from 'react-native';

import { api } from '../../src/api/client';
import { DateCardView } from '../../src/components/DateCardView';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { ErrorText, Page } from '../../src/onboarding/ui';

export default function DateCardStep() {
  const { busy, failure, submit } = useSubmit('date-card');

  const build = () =>
    submit(async () => {
      unwrap(await api.POST('/me/date-card/build', { body: { provisional: false } }));
    });
  useEffect(() => void build(), []); // once, on opening

  const confirm = () =>
    submit(async () => {
      unwrap(await api.POST('/me/date-card/confirm'));
      router.replace('/');
    });

  return (
    <Page intro="This is everything your agent knows about you.">
      <DateCardView
        waiting={
          <>
            <Text>Your date card is being written. This can take a minute.</Text>
            <ErrorText>{failure?.message}</ErrorText>
            {failure && <Button title="Retry" disabled={busy} onPress={build} />}
          </>
        }>
        <ErrorText>{failure?.message}</ErrorText>
        {/* Not held back by a delete: a rebuild that fails must not strand anyone here. */}
        <Button title="Confirm" disabled={busy} onPress={confirm} />
      </DateCardView>
    </Page>
  );
}
