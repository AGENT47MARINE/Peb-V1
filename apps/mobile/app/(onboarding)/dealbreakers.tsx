import { useState } from 'react';
import { Button } from 'react-native';

import { api } from '../../src/api/client';
import type { components } from '../../src/api/schema';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Choices, ErrorText, Heading, Page } from '../../src/onboarding/ui';

type Answers = components['schemas']['Dealbreakers'];

const KIDS = [['want', 'want'], ['dont_want', "don't want"], ['open', 'open']] as const;
const SMOKING = [['yes', 'yes'], ['no', 'no'], ['sometimes', 'sometimes']] as const;
const INTENT = [['long_term', 'long term'], ['casual', 'casual'], ['figuring_out', 'figuring it out']] as const;

export default function Dealbreakers() {
  const [answers, setAnswers] = useState<Partial<Answers>>({});
  const { busy, failure, submit } = useSubmit('dealbreakers');
  const set = (change: Partial<Answers>) => setAnswers((all) => ({ ...all, ...change }));
  const { kids, smoking, intent } = answers;

  const save = () =>
    submit(async () => {
      unwrap(await api.PUT('/me/dealbreakers', { body: answers as Answers }));
      await goNext('dealbreakers');
    });

  return (
    <Page>
      <Heading>Kids</Heading>
      <Choices testID="kids" options={KIDS} selected={kids ? [kids] : []} onPress={(v) => set({ kids: v })} />
      <Heading>Do you smoke?</Heading>
      <Choices testID="smoking" options={SMOKING} selected={smoking ? [smoking] : []} onPress={(v) => set({ smoking: v })} />
      <Heading>Looking for</Heading>
      <Choices testID="intent" options={INTENT} selected={intent ? [intent] : []} onPress={(v) => set({ intent: v })} />
      <ErrorText>{failure?.message}</ErrorText>
      <Button title="Continue" disabled={busy || !kids || !smoking || !intent} onPress={save} />
    </Page>
  );
}
