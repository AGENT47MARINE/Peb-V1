import { useCallback, useEffect, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { go, loadMe, resumeStep } from '../../src/onboarding/flow';

/** Sends an unfinished user back into onboarding. The rest is a placeholder until the drop. */
export default function Home() {
  const [status, setStatus] = useState<'loading' | 'ready' | 'offline'>('loading');

  const load = useCallback(() => {
    setStatus('loading');
    loadMe().then(
      ({ me, state }) => {
        if (me.onboarding_complete) setStatus('ready');
        else go(resumeStep(me.onboarding_step, state));
      },
      () => setStatus('offline'),
    );
  }, []);
  useEffect(load, [load]);

  return (
    <View style={styles.page}>
      {status === 'ready' && <Text>You're signed in.</Text>}
      {status === 'offline' && (
        <>
          <Text>Can't reach the server</Text>
          <Button title="Retry" onPress={load} />
        </>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  page: { alignItems: 'center', flex: 1, gap: 16, justifyContent: 'center', padding: 24 },
});
