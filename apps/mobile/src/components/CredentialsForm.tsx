import { useState } from 'react';
import { Button, ScrollView, StyleSheet, Text, TextInput } from 'react-native';

import { authStore } from '../auth/store';

type Result = {
  data?: { token: string };
  error?: unknown;
  response: Response;
};

type Props = {
  title: string;
  action: string;
  submit(body: { username: string; pin: string }): Promise<Result>;
};

/** Username and PIN, shared by sign-up and sign-in. */
export function CredentialsForm({ title, action, submit }: Props) {
  const [username, setUsername] = useState('');
  const [pin, setPin] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function onPress() {
    if (!username.trim()) return setMessage('Enter a username');
    if (!/^\d{4,6}$/.test(pin)) return setMessage('PIN must be 4 to 6 digits');
    setMessage('');
    setBusy(true);
    try {
      const { data, error, response } = await submit({ username: username.trim(), pin });
      if (data) return authStore.getState().signIn(data.token);
      if (response.status === 423) return; // the API client has already said how long to wait
      const detail = (error as { detail?: unknown } | undefined)?.detail;
      setMessage(typeof detail === 'string' ? detail : 'Something went wrong');
    } catch {
      setMessage("Can't reach the server");
    } finally {
      setBusy(false);
    }
  }

  return (
    <ScrollView contentContainerStyle={styles.form} keyboardShouldPersistTaps="handled">
      <Text style={styles.title}>{title}</Text>
      <TextInput
        style={styles.input}
        accessibilityLabel="Username"
        placeholder="Username"
        autoCapitalize="none"
        autoCorrect={false}
        maxLength={32}
        value={username}
        onChangeText={setUsername}
      />
      <TextInput
        style={styles.input}
        accessibilityLabel="PIN"
        placeholder="PIN (4–6 digits)"
        keyboardType="number-pad"
        secureTextEntry
        maxLength={6}
        value={pin}
        onChangeText={setPin}
      />
      {message ? (
        <Text accessibilityRole="alert" style={styles.message}>
          {message}
        </Text>
      ) : null}
      <Button title={action} onPress={onPress} disabled={busy} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  form: { flexGrow: 1, gap: 16, justifyContent: 'center', padding: 24 },
  title: { fontSize: 24, fontWeight: '600' },
  input: { borderColor: '#999', borderRadius: 8, borderWidth: 1, padding: 12 },
  message: { color: '#b00020' },
});
