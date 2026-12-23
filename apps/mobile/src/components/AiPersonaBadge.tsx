import { StyleSheet, Text } from 'react-native';

/** Shown on every surface that shows a synthetic user. */
export function AiPersonaBadge() {
  return <Text style={styles.badge}>AI persona</Text>;
}

const styles = StyleSheet.create({
  badge: {
    alignSelf: 'flex-start',
    backgroundColor: '#ede7f6',
    borderRadius: 8,
    color: '#4527a0',
    fontSize: 12,
    fontWeight: '600',
    overflow: 'hidden',
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
});
