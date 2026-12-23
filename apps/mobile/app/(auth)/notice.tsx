import { router } from 'expo-router';
import { Button, ScrollView, StyleSheet, Text } from 'react-native';

const OWNER = process.env.EXPO_PUBLIC_OWNER_NAME ?? 'the owner';

export default function Notice() {
  return (
    <ScrollView contentContainerStyle={styles.page}>
      <Text style={styles.text}>
        {`PEBBLIN test build. Everything you enter stays on ${OWNER}'s laptop. Some profiles are AI personas, always marked "AI persona". You can ask for your data to be wiped anytime.`}
      </Text>
      <Text style={styles.text}>Every chat message from a real person is typed by that person.</Text>
      <Button title="Create an account" onPress={() => router.push('/signup')} />
      <Button title="I already have an account" onPress={() => router.push('/login')} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  page: { flexGrow: 1, gap: 16, justifyContent: 'center', padding: 24 },
  text: { fontSize: 16, lineHeight: 24 },
});
