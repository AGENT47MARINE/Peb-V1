import { useState } from 'react';
import { Alert, Button, Modal, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { callByPath } from '../api/client';
import { authStore } from '../auth/store';

/** The header title. In development builds a long press opens the developer actions. */
export function DevMenu({ title }: { title: string }) {
  const [open, setOpen] = useState(false);
  const [syntheticId, setSyntheticId] = useState('');
  const [status, setStatus] = useState('');

  async function run(label: string, method: 'post' | 'delete', path: string) {
    try {
      const response = await callByPath(method, path);
      setStatus(`${label}: ${response.ok ? 'done' : `failed (${response.status})`}`);
      return response.ok;
    } catch {
      setStatus(`${label}: can't reach the server`);
      return false;
    }
  }

  function wipe() {
    Alert.alert('Wipe my data?', 'This deletes your account and everything in it.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Wipe',
        style: 'destructive',
        onPress: async () => {
          if (await run('Wipe my data', 'delete', '/dev/me')) authStore.getState().signOut();
        },
      },
    ]);
  }

  return (
    <>
      <Pressable onLongPress={() => __DEV__ && setOpen(true)}>
        <Text style={styles.title}>{title}</Text>
      </Pressable>
      {open && (
        <Modal animationType="slide" onRequestClose={() => setOpen(false)}>
          <View style={styles.menu}>
            <Text style={styles.title}>Developer menu</Text>
            <Button title="Refresh drop" onPress={() => run('Refresh drop', 'post', '/dev/drop/refresh')} />
            <Button title="Reset day" onPress={() => run('Reset day', 'post', '/dev/reset-day')} />
            <TextInput
              style={styles.input}
              placeholder="Synthetic user id"
              keyboardType="number-pad"
              value={syntheticId}
              onChangeText={setSyntheticId}
            />
            <Button
              title="Force synthetic interest"
              disabled={!/^\d+$/.test(syntheticId)}
              onPress={() =>
                run('Force synthetic interest', 'post', `/dev/synthetic/${syntheticId}/interested`)
              }
            />
            <Button title="Wipe my data" color="#b00020" onPress={wipe} />
            <Text>{status}</Text>
            <Button title="Close" onPress={() => setOpen(false)} />
          </View>
        </Modal>
      )}
    </>
  );
}

const styles = StyleSheet.create({
  title: { fontSize: 18, fontWeight: '600' },
  menu: { flex: 1, gap: 16, justifyContent: 'center', padding: 24 },
  input: { borderColor: '#999', borderRadius: 8, borderWidth: 1, padding: 12 },
});
