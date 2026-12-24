import { useState } from 'react';
import { Button, Switch, Text, View } from 'react-native';

import { api } from '../../src/api/client';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { ErrorText, Field, Page, styles } from '../../src/onboarding/ui';

const TOPICS = [
  ['work', 'Work', "e.g. I'm in design"],
  ['family', 'Family', 'e.g. Close to my younger sister'],
  ['past_relationships', 'Past relationships', 'Optional'],
] as const;

type Name = (typeof TOPICS)[number][0];
type Topic = { on: boolean; line: string };

const OFF: Topic = { on: false, line: '' };

export default function Share() {
  const [topics, setTopics] = useState<Record<Name, Topic>>({ work: OFF, family: OFF, past_relationships: OFF });
  const { busy, failure, submit } = useSubmit('share');
  const set = (name: Name, change: Partial<Topic>) =>
    setTopics((all) => ({ ...all, [name]: { ...all[name], ...change } }));

  const save = () =>
    submit(async () => {
      const sent = ({ on, line }: Topic) => ({ on, line: on && line.trim() ? line.trim() : null });
      unwrap(
        await api.PUT('/me/share', {
          body: {
            work: sent(topics.work),
            family: sent(topics.family),
            past_relationships: sent(topics.past_relationships),
          },
        }),
      );
      await goNext('share');
    });

  return (
    <Page intro="Your agent politely declines a topic that's off. With a topic on, only your one line is shared.">
      {TOPICS.map(([name, label, example]) => (
        <View key={name} style={styles.field}>
          <View style={[styles.row, { alignItems: 'center', justifyContent: 'space-between' }]}>
            <Text style={styles.heading}>{label}</Text>
            <Switch accessibilityLabel={label} value={topics[name].on} onValueChange={(on) => set(name, { on })} />
          </View>
          {topics[name].on && (
            <Field
              label={`One line about ${label.toLowerCase()} (optional)`}
              placeholder={example}
              value={topics[name].line}
              onChangeText={(line) => set(name, { line })}
              maxLength={120}
              error={failure?.field === `share.${name}.line` ? failure.message : null}
            />
          )}
        </View>
      ))}
      <ErrorText>{failure && !failure.field ? failure.message : null}</ErrorText>
      <Button title="Continue" disabled={busy} onPress={save} />
    </Page>
  );
}
