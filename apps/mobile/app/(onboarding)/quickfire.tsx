import { useMemo, useState } from 'react';
import { Button, Text, View } from 'react-native';

import { api } from '../../src/api/client';
import { useBank } from '../../src/onboarding/bank';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Chip, ErrorText, Field, Heading, Page, styles, toggle } from '../../src/onboarding/ui';

const PAIRS = 15;
const PEEVES = 3;
const SIDES = ['left', 'right'] as const;

export default function Quickfire() {
  const bank = useBank(() => api.GET('/quickfire'));
  const peeveBank = useBank(() => api.GET('/pet-peeves'));
  // A different 15 for each tester, fixed for as long as the screen is open.
  const pairs = useMemo(
    () => bank.data && [...bank.data].sort(() => Math.random() - 0.5).slice(0, PAIRS),
    [bank.data],
  );
  const [choices, setChoices] = useState<Record<string, 'left' | 'right'>>({});
  const [peeves, setPeeves] = useState<string[]>([]);
  const [takes, setTakes] = useState(['', '']);
  const { busy, failure, submit } = useSubmit('quickfire');
  const answered = Object.keys(choices).length;

  // Which boxes were sent, so that "hot_takes.0" finds the box it came from.
  const sent = takes.flatMap((take, box) => (take.trim() ? [box] : []));
  const takeError = (box: number) =>
    failure?.field === `hot_takes.${sent.indexOf(box)}` ? failure.message : null;

  const save = () =>
    submit(async () => {
      unwrap(await api.PUT('/me/hot-takes', { body: sent.map((box) => takes[box].trim()) }));
      unwrap(await api.PUT('/me/pet-peeves', { body: peeves }));
      // Last: this is the save that finishes the step.
      const body = Object.entries(choices).map(([pair_id, choice]) => ({ pair_id, choice }));
      unwrap(await api.PUT('/me/quickfire', { body }));
      await goNext('quickfire');
    });

  return (
    <Page intro="This or that. Go with your gut.">
      <Text>{`${answered} of ${PAIRS}`}</Text>
      {pairs?.map((pair) => (
        <View key={pair.id} style={styles.row}>
          {SIDES.map((side) => (
            <Chip
              key={side}
              testID={`pair-${pair.id}-${side}`}
              label={pair[side]}
              selected={choices[pair.id] === side}
              onPress={() => setChoices((all) => ({ ...all, [pair.id]: side }))}
            />
          ))}
        </View>
      ))}
      {bank.failed}
      <Heading>{`Pick ${PEEVES} pet peeves`}</Heading>
      <View style={styles.row}>
        {peeveBank.data?.map((peeve) => (
          <Chip
            key={peeve.id}
            label={peeve.text}
            selected={peeves.includes(peeve.id)}
            disabled={peeves.length === PEEVES && !peeves.includes(peeve.id)}
            onPress={() => setPeeves((all) => toggle(all, peeve.id, PEEVES))}
          />
        ))}
      </View>
      {peeveBank.failed}
      <Heading>Hot takes (optional)</Heading>
      {takes.map((take, box) => (
        <Field
          key={box}
          label={`Hot take ${box + 1}`}
          value={take}
          onChangeText={(text) => setTakes((all) => all.map((old, i) => (i === box ? text : old)))}
          maxLength={120}
          error={takeError(box)}
          errorID={`error-hot-${box}`}
        />
      ))}
      <ErrorText>{failure && !failure.field ? failure.message : null}</ErrorText>
      <Button title="Continue" disabled={busy || answered < PAIRS || peeves.length < PEEVES} onPress={save} />
    </Page>
  );
}
