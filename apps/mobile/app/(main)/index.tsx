import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { failureOf } from '../../src/api/result';
import { go, loadMe, resumeStep } from '../../src/onboarding/flow';

/** Sends an unfinished user back into onboarding, and everyone else to the drop. */
export default function Home() {
  const [problem, setProblem] = useState<string | null>(null);

  const load = useCallback(() => {
    setProblem(null);
    loadMe().then(
      ({ me, state }) => {
        if (me.onboarding_complete) router.replace('/drop');
        else go(resumeStep(me.onboarding_step, state));
      },
      (error) => setProblem(failureOf(error).message),
    );
  }, []);
  useEffect(load, [load]);

  return (
    <View style={styles.page}>
      {problem && (
        <>
          <Text>{problem}</Text>
          <Button title="Retry" onPress={load} />
        </>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  page: { alignItems: 'center', flex: 1, gap: 16, justifyContent: 'center', padding: 24 },
});
