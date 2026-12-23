import { Stack } from 'expo-router';

export const unstable_settings = { anchor: 'notice' };

export default function AuthLayout() {
  return (
    <Stack>
      <Stack.Screen name="notice" options={{ title: 'PEBBLIN' }} />
      <Stack.Screen name="signup" options={{ title: 'Create an account' }} />
      <Stack.Screen name="login" options={{ title: 'Sign in' }} />
    </Stack>
  );
}
