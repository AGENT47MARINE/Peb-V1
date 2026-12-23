import { StyleSheet, Text, View } from 'react-native';

/** Placeholder home until the onboarding and drop screens exist. */
export default function Home() {
  return (
    <View style={styles.page}>
      <Text>You're signed in.</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  page: { alignItems: 'center', flex: 1, justifyContent: 'center' },
});
