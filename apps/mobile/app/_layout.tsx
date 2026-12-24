import { Stack } from 'expo-router';
import { useEffect, useSyncExternalStore } from 'react';

import { authStore } from '../src/auth/store';
import { startInvitePrompt } from '../src/premiere/invitePrompt';
import { startRealtime } from '../src/realtime/events';
import { startFeed } from '../src/realtime/feed';

export default function RootLayout() {
  const token = authStore((state) => state.token);
  const loaded = useSyncExternalStore(authStore.persist.onFinishHydration, authStore.persist.hasHydrated);

  useEffect(() => {
    if (!token) return;
    const stopFeed = startFeed(); // listening before the stream opens
    const stopPrompt = startInvitePrompt();
    const stop = startRealtime();
    return () => {
      stop();
      stopPrompt();
      stopFeed();
    };
  }, [token]);

  if (!loaded) return null; // the stored session is still being read
  return (
    <Stack screenOptions={{ headerShown: false }}>
      <Stack.Protected guard={!token}>
        <Stack.Screen name="(auth)" />
      </Stack.Protected>
      <Stack.Protected guard={!!token}>
        <Stack.Screen name="(main)" />
        <Stack.Screen name="(onboarding)" />
        <Stack.Screen name="date/[id]" options={{ headerShown: true, title: 'The full date' }} />
        <Stack.Screen name="chat/[id]" options={{ headerShown: true, title: 'Chat' }} />
        <Stack.Screen name="premiere/[id]" options={{ headerShown: true, title: 'The premiere' }} />
      </Stack.Protected>
    </Stack>
  );
}
