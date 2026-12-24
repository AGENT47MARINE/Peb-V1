import { Stack } from 'expo-router';
import { View } from 'react-native';

import { Toast } from '../../src/onboarding/toast';

export default function OnboardingLayout() {
  return (
    <View style={{ flex: 1 }}>
      {/* Screens replace one another, so there is no going back over saved answers. */}
      <Stack screenOptions={{ headerBackVisible: false, gestureEnabled: false }}>
        <Stack.Screen name="consents" options={{ title: 'Your choices' }} />
        <Stack.Screen name="basics" options={{ title: 'About you' }} />
        <Stack.Screen name="location" options={{ title: 'Where you are' }} />
        <Stack.Screen name="profile-photos" options={{ title: 'Profile photos' }} />
        <Stack.Screen name="interest-photos" options={{ title: 'Things you love' }} />
        <Stack.Screen name="prompts" options={{ title: 'Prompts' }} />
        <Stack.Screen name="quickfire" options={{ title: 'Quick-fire' }} />
        <Stack.Screen name="dealbreakers" options={{ title: 'Dealbreakers' }} />
        <Stack.Screen name="share" options={{ title: 'What your agent may share' }} />
        <Stack.Screen name="practice" options={{ title: 'Practice date' }} />
        <Stack.Screen name="date-card" options={{ title: 'Your date card' }} />
      </Stack>
      <Toast />
    </View>
  );
}
