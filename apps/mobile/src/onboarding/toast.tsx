import { useEffect } from 'react';
import { Pressable, StyleSheet, Text } from 'react-native';
import { create } from 'zustand';

const SHOWN_MS = 6_000;

const toastStore = create<{ lines: string[] }>(() => ({ lines: [] }));

export const showToast = (lines: string[]) => toastStore.setState({ lines });

const clear = () => toastStore.setState({ lines: [] });

/** Sits above the screens, so a notice outlives the screen that caused it. */
export function Toast() {
  const lines = toastStore((state) => state.lines);
  useEffect(() => {
    if (!lines.length) return;
    const timer = setTimeout(clear, SHOWN_MS);
    return () => clearTimeout(timer);
  }, [lines]);

  if (!lines.length) return null;
  return (
    <Pressable accessibilityRole="alert" accessibilityLiveRegion="polite" style={styles.toast} onPress={clear}>
      {lines.map((line) => (
        <Text key={line} style={styles.text}>
          {line}
        </Text>
      ))}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  toast: {
    backgroundColor: '#323232',
    borderRadius: 8,
    bottom: 32,
    gap: 4,
    left: 16,
    padding: 16,
    position: 'absolute',
    right: 16,
  },
  text: { color: '#fff' },
});
