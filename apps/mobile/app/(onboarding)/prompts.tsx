import { useState } from 'react';
import { Button } from 'react-native';

import { api } from '../../src/api/client';
import { useBank } from '../../src/onboarding/bank';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { ErrorText, Field, Page } from '../../src/onboarding/ui';

export default function Prompts() {
  const prompts = useBank(() => api.GET('/prompts'));
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const { busy, failure, submit } = useSubmit('prompts');
  const answered = Object.entries(answers)
    .filter(([, answer]) => answer.trim())
    .map(([prompt_id, answer]) => ({ prompt_id, answer: answer.trim() }));

  const save = () =>
    submit(async () => {
      unwrap(await api.PUT('/me/prompts', { body: answered }));
      await goNext('prompts');
    });

  return (
    <Page intro="Answer at least 3.">
      {prompts.data?.map((prompt) => (
        <Field
          key={prompt.id}
          label={prompt.text}
          value={answers[prompt.id] ?? ''}
          onChangeText={(text) => setAnswers((all) => ({ ...all, [prompt.id]: text }))}
          maxLength={300}
          multiline
          error={failure?.field === `prompts.${prompt.id}` ? failure.message : null}
        />
      ))}
      {prompts.failed}
      <ErrorText>{failure && !failure.field ? failure.message : null}</ErrorText>
      <Button title="Continue" disabled={busy || answered.length < 3} onPress={save} />
    </Page>
  );
}
