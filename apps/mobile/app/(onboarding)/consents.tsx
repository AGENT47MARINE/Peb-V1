import { useState } from 'react';
import { Button, Text } from 'react-native';

import { api } from '../../src/api/client';
import { goNext, loadMe } from '../../src/onboarding/flow';
import { consentStore } from '../../src/onboarding/store';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Choices, ErrorText, Heading, Page } from '../../src/onboarding/ui';

type Mode = 'scout' | 'ask' | 'off';
type Switch = 'on' | 'off';

const SWITCH = [['on', 'On'], ['off', 'Off']] as const;
const MODES = [['scout', 'Scout for me'], ['ask', 'Ask me first'], ['off', 'Off']] as const;
const MODE_MEANS: Record<Mode, string> = {
  scout: "Your agent may go on short dates with people recommended to you, before you've seen them.",
  ask: "Your agent only meets people you've already liked.",
  off: 'No AI dates of any kind. People see your plain profile card.',
};

export default function Consents() {
  const [photo, setPhoto] = useState<Switch>();
  const [mode, setMode] = useState<Mode>();
  const [watch, setWatch] = useState<Switch>();
  const { busy, failure, submit } = useSubmit('consents');
  const chosen = photo && mode && (mode === 'off' || watch);

  const save = () =>
    submit(async () => {
      const body = {
        photo_analysis: photo === 'on',
        ai_mode: mode!,
        watch_together: mode !== 'off' && watch === 'on',
      };
      unwrap(await api.PUT('/me/consents', { body }));
      const { me } = await loadMe();
      consentStore.setState({ userId: me.id, photo_analysis: body.photo_analysis });
      await goNext('consents');
    });

  return (
    <Page intro="Three separate choices. You decide each one.">
      <Heading>Photo analysis</Heading>
      <Text>Suggests interest tags from photos of things you love.</Text>
      <Choices testID="photo" options={SWITCH} selected={photo ? [photo] : []} onPress={setPhoto} />
      <Heading>AI dates</Heading>
      <Text>{mode ? MODE_MEANS[mode] : 'Whether your agent goes on dates for you.'}</Text>
      <Choices testID="mode" options={MODES} selected={mode ? [mode] : []} onPress={setMode} />
      {mode !== 'off' && (
        <>
          <Heading>Watch together</Heading>
          <Text>Whether a match may watch a premiere live with you.</Text>
          <Choices testID="watch" options={SWITCH} selected={watch ? [watch] : []} onPress={setWatch} />
        </>
      )}
      <ErrorText>{failure?.message}</ErrorText>
      <Button title="Continue" disabled={busy || !chosen} onPress={save} />
    </Page>
  );
}
