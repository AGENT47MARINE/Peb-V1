import { Stack } from 'expo-router';
import { useEffect, useSyncExternalStore } from 'react';

import { authStore } from '../src/auth/store';
import { startRealtime } from '../src/realtime/events';

export default function RootLayout() {
  const token = authStore((state) => state.token);
  const loaded = useSyncExternalStore(authStore.persist.onFinishHydration, authStore.persist.hasHydrated);

  useEffect(() => (token ? startRealtime() : undefined), [token]);

  if (!loaded) return null; // the stored session is still being read
  return (
    <Stack screenOptions={{ headerShown: false }}>
      <Stack.Protected guard={!token}>
        <Stack.Screen name="(auth)" />
      </Stack.Protected>
      <Stack.Protected guard={!!token}>
        <Stack.Screen name="(main)" />
        <Stack.Screen name="(onboarding)" />
      </Stack.Protected>
    </Stack>
  );
}
