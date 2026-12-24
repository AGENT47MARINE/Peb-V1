import { useState } from 'react';
import { Button } from 'react-native';

import { api } from '../../src/api/client';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Choices, ErrorText, Field, Heading, Page, toggle } from '../../src/onboarding/ui';

type Gender = 'woman' | 'man' | 'nonbinary';

const GENDERS = [['woman', 'woman'], ['man', 'man'], ['nonbinary', 'nonbinary']] as const;

export default function Basics() {
  const [firstName, setFirstName] = useState('');
  const [born, setBorn] = useState('');
  const [gender, setGender] = useState<Gender>();
  const [interested, setInterested] = useState<Gender[]>([]);
  const [ageMin, setAgeMin] = useState('');
  const [ageMax, setAgeMax] = useState('');
  const [maxKm, setMaxKm] = useState('');
  const { busy, failure, setFailure, submit } = useSubmit('basics');

  function save() {
    const numbers = [ageMin, ageMax, maxKm].map(Number);
    if (!firstName.trim() || !gender || !interested.length || numbers.some((n) => !(n > 0))) {
      return setFailure({ message: 'Fill in every field' });
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(born)) {
      return setFailure({ field: 'birth_date', message: 'Enter your date of birth as YYYY-MM-DD' });
    }
    const [age_min, age_max, max_km] = numbers;
    return submit(async () => {
      unwrap(
        await api.PUT('/me/basics', {
          body: {
            first_name: firstName.trim(),
            birth_date: born,
            gender,
            interested_in: interested,
            age_min,
            age_max,
            max_km,
          },
        }),
      );
      await goNext('basics');
    });
  }

  const at = (field: string) => (failure?.field === field ? failure.message : null);
  return (
    <Page>
      <Field label="First name" value={firstName} onChangeText={setFirstName} maxLength={30} error={at('first_name')} />
      <Field
        label="Date of birth (YYYY-MM-DD)"
        value={born}
        onChangeText={setBorn}
        keyboardType="numbers-and-punctuation"
        maxLength={10}
        error={at('birth_date')}
      />
      <Heading>I am a</Heading>
      <Choices testID="gender" options={GENDERS} selected={gender ? [gender] : []} onPress={setGender} />
      <Heading>Interested in</Heading>
      <Choices
        testID="interested"
        options={GENDERS}
        selected={interested}
        onPress={(value) => setInterested((all) => toggle(all, value))}
      />
      <Field label="Youngest age" value={ageMin} onChangeText={setAgeMin} keyboardType="number-pad" maxLength={2} />
      <Field label="Oldest age" value={ageMax} onChangeText={setAgeMax} keyboardType="number-pad" maxLength={2} />
      <Field label="Maximum distance (km)" value={maxKm} onChangeText={setMaxKm} keyboardType="number-pad" maxLength={3} />
      <ErrorText>{failure && !failure.field ? failure.message : null}</ErrorText>
      <Button title="Continue" disabled={busy} onPress={save} />
    </Page>
  );
}
