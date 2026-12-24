import * as Location from 'expo-location';
import { Button, View } from 'react-native';

import { api } from '../../src/api/client';
import { useBank } from '../../src/onboarding/bank';
import { goNext } from '../../src/onboarding/flow';
import { unwrap, useSubmit } from '../../src/onboarding/submit';
import { Chip, ErrorText, Heading, Page, styles } from '../../src/onboarding/ui';

export default function LocationStep() {
  const cities = useBank(() => api.GET('/cities'));
  const { busy, failure, setFailure, submit } = useSubmit('location');

  const save = (body: { lat: number; lon: number } | { city_id: string }) =>
    submit(async () => {
      unwrap(await api.PUT('/me/location', { body }));
      await goNext('location');
    });

  async function useGps() {
    try {
      const { granted } = await Location.requestForegroundPermissionsAsync();
      if (!granted) return setFailure({ message: 'Location permission is off. Pick a city below.' });
      const { coords } = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.Balanced });
      await save({ lat: coords.latitude, lon: coords.longitude });
    } catch {
      setFailure({ message: "Couldn't read your location. Pick a city below." });
    }
  }

  return (
    <Page intro="Only the area you're in is kept, and others see a distance band, never a place.">
      <Button title="Use my location" disabled={busy} onPress={useGps} />
      <ErrorText>{failure?.message}</ErrorText>
      <Heading>Or pick a city</Heading>
      <View style={styles.row}>
        {cities.data?.map((city) => (
          <Chip key={city.id} label={city.name} disabled={busy} onPress={() => save({ city_id: city.id })} />
        ))}
      </View>
      {cities.failed}
    </Page>
  );
}
