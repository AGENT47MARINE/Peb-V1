import { router, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Text } from 'react-native';

import { api } from '../../src/api/client';
import type { components } from '../../src/api/schema';
import { DateCardView } from '../../src/components/DateCardView';
import { InterestTags } from '../../src/components/InterestTags';
import { loadMe } from '../../src/onboarding/flow';
import { consentStore } from '../../src/onboarding/store';
import { failureOf, unwrap, useSubmit } from '../../src/onboarding/submit';
import { Choices, ErrorText, Heading, Page } from '../../src/onboarding/ui';
import { useForegroundEffect } from '../../src/realtime/foreground';

type Me = components['schemas']['Me'];
type Consents = components['schemas']['Consents'];

const SWITCH = [['on', 'On'], ['off', 'Off']] as const;
const MODES = [['scout', 'Scout for me'], ['ask', 'Ask me first'], ['off', 'Off']] as const;

/** Modes and consents, which can change at any time (spec 5.3). */
export default function Profile() {
  const [me, setMe] = useState<Me>();
  const [problem, setProblem] = useState<string | null>(null);
  const [showCard, setShowCard] = useState(false);
  const [showTags, setShowTags] = useState(false);
  const { tags } = useLocalSearchParams<{ tags?: string }>(); // from "Your photo tags are ready"
  useEffect(() => {
    if (!tags) return;
    setShowTags(true);
    router.setParams({ tags: undefined }); // so the next visit is heard too
  }, [tags]);
  const { busy, failure, submit } = useSubmit();

  const load = useCallback(() => {
    loadMe().then(
      (loaded) => {
        setMe(loaded.me);
        setProblem(null);
      },
      (error) => setProblem(failureOf(error).message),
    );
  }, []);
  useForegroundEffect(load);

  if (!me) {
    return (
      <Page>
        {problem && (
          <>
            <ErrorText>{problem}</ErrorText>
            <Button title="Retry" onPress={load} />
          </>
        )}
      </Page>
    );
  }

  const save = (change: Partial<Consents>) =>
    submit(async () => {
      const body = {
        photo_analysis: me.photo_analysis,
        ai_mode: me.ai_mode as Consents['ai_mode'],
        watch_together: me.watch_together,
        ...change,
      };
      // The reply is what the server kept: Off also switches Watch together off.
      const kept = unwrap(await api.PUT('/me/consents', { body }));
      setMe({ ...me, ...kept });
      consentStore.setState({ userId: me.id, photo_analysis: kept.photo_analysis });
    });

  const setPhoto = (value: 'on' | 'off') => {
    if ((value === 'on') === me.photo_analysis) return;
    if (value === 'on') return void save({ photo_analysis: true });
    Alert.alert(
      'Turn off photo analysis?',
      'This deletes your interest photos and the tags that came from them.',
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Delete', style: 'destructive', onPress: () => void save({ photo_analysis: false }) },
      ],
    );
  };

  return (
    <Page>
      <Heading>Photo analysis</Heading>
      <Text>Suggests interest tags from photos of things you love.</Text>
      <Choices testID="photo" options={SWITCH} selected={[me.photo_analysis ? 'on' : 'off']} onPress={setPhoto} />
      {me.photo_analysis && (
        <Button
          title={showTags ? 'Hide your interest tags' : 'View your interest tags'}
          onPress={() => setShowTags(!showTags)}
        />
      )}
      {me.photo_analysis && showTags && <InterestTags />}
      <Heading>AI dates</Heading>
      <Choices
        testID="mode"
        options={MODES}
        selected={[me.ai_mode as Consents['ai_mode']]}
        onPress={(ai_mode) => ai_mode !== me.ai_mode && void save({ ai_mode })}
      />
      {me.ai_mode !== 'off' && (
        <>
          <Heading>Watch together</Heading>
          <Text>Whether a match may watch a premiere live with you.</Text>
          <Choices
            testID="watch"
            options={SWITCH}
            selected={[me.watch_together ? 'on' : 'off']}
            onPress={(value) => void save({ watch_together: value === 'on' })}
          />
        </>
      )}
      {busy && <Text>Saving…</Text>}
      <ErrorText>{failure?.message}</ErrorText>
      {me.ai_mode !== 'off' && (
        <Button
          title="Redo the practice date"
          onPress={() => router.push({ pathname: '/practice', params: { redo: 'yes' } })}
        />
      )}
      <Button
        title={showCard ? 'Hide your date card' : 'View your date card'}
        onPress={() => setShowCard(!showCard)}
      />
      {showCard && <DateCardView />}
    </Page>
  );
}
