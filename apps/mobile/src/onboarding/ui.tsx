/** The few pieces every onboarding screen is built from. */
import type { ReactNode } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, TextInput, type TextInputProps, View } from 'react-native';

export function Page({ intro, children }: { intro?: string; children: ReactNode }) {
  return (
    <ScrollView contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
      {intro ? <Text style={styles.intro}>{intro}</Text> : null}
      {children}
    </ScrollView>
  );
}

export function Heading({ children }: { children: ReactNode }) {
  return <Text style={styles.heading}>{children}</Text>;
}

export function ErrorText({ children, testID }: { children?: string | null; testID?: string }) {
  if (!children) return null;
  return (
    <Text accessibilityRole="alert" testID={testID} style={styles.error}>
      {children}
    </Text>
  );
}

type FieldProps = TextInputProps & { label: string; error?: string | null; errorID?: string };

export function Field({ label, error, errorID, ...input }: FieldProps) {
  return (
    <View style={styles.field}>
      <Text>{label}</Text>
      <TextInput accessibilityLabel={label} style={styles.input} {...input} />
      <ErrorText testID={errorID}>{error}</ErrorText>
    </View>
  );
}

type ChipProps = {
  label: string;
  selected?: boolean;
  disabled?: boolean;
  testID?: string;
  accessibilityLabel?: string;
  onPress(): void;
};

export function Chip({ label, selected = false, disabled = false, ...props }: ChipProps) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected, disabled }}
      disabled={disabled}
      style={[styles.chip, selected && styles.selected, disabled && styles.disabled]}
      {...props}>
      <Text style={selected && styles.selectedText}>{label}</Text>
    </Pressable>
  );
}

type ChoicesProps<T extends string> = {
  options: readonly (readonly [value: T, label: string])[];
  selected: readonly NoInfer<T>[];
  testID: string;
  onPress(value: NoInfer<T>): void;
};

export function Choices<T extends string>({ options, selected, testID, onPress }: ChoicesProps<T>) {
  return (
    <View style={styles.row}>
      {options.map(([value, label]) => (
        <Chip
          key={value}
          testID={`${testID}-${value}`}
          label={label}
          selected={selected.includes(value)}
          onPress={() => onPress(value)}
        />
      ))}
    </View>
  );
}

/** Adds `value` to the list, or takes it out, keeping at most `max`. */
export function toggle<T>(list: T[], value: T, max = Infinity): T[] {
  if (list.includes(value)) return list.filter((other) => other !== value);
  return list.length < max ? [...list, value] : list;
}

export const styles = StyleSheet.create({
  page: { gap: 16, padding: 24, paddingBottom: 96 },
  intro: { fontSize: 16, lineHeight: 24 },
  heading: { fontSize: 18, fontWeight: '600' },
  error: { color: '#b00020' },
  field: { gap: 6 },
  /** For a link in small type: room for a finger. */
  touch: { alignSelf: 'flex-start', justifyContent: 'center', minHeight: 44, minWidth: 44 },
  input: { borderColor: '#999', borderRadius: 8, borderWidth: 1, padding: 12 },
  row: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  chip: { borderColor: '#999', borderRadius: 20, borderWidth: 1, paddingHorizontal: 14, paddingVertical: 10 },
  selected: { backgroundColor: '#4527a0', borderColor: '#4527a0' },
  selectedText: { color: '#fff' },
  disabled: { opacity: 0.4 },
});
