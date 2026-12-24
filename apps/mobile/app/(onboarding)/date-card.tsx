import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { Button, Text } from 'react-native';

import { api } from '../../src/api/client';
import { DateCardView, requestBuild, WRITING } from '../../src/components/DateCardView';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { ErrorText, Page } from '../../src/onboarding/ui';

export default function DateCardStep() {
  // Until this build is asked for, the server may still give the provisional card, or say
  // that some older build failed. So the card is not looked at before.
  const [asked, setAsked] = useState(false);
  const { busy, failure, submit } = useSubmit('date-card');

  const build = () =>
    submit(async () => {
      await requestBuild();
      setAsked(true);
    });
  useEffect(() => void build(), []); // once, on opening

  const confirm = () =>
    submit(async () => {
      unwrap(await api.POST('/me/date-card/confirm'));
      router.replace('/');
    });

  return (
    <Page intro="This is everything your agent knows about you.">
      {asked ? (
        <DateCardView step="date-card">
          <ErrorText>{failure?.message}</ErrorText>
          {/* Not held back by a delete: a rebuild that fails must not strand anyone here. */}
          <Button title="Confirm" disabled={busy} onPress={confirm} />
        </DateCardView>
      ) : failure ? (
        <>
          <ErrorText>{failure.message}</ErrorText>
          <Button title="Try again" disabled={busy} onPress={build} />
        </>
      ) : (
        <Text>{WRITING}</Text>
      )}
    </Page>
  );
}
