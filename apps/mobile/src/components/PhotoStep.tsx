/** Adding photos, shared by the profile-photo and interest-photo screens. */
import * as ImagePicker from 'expo-image-picker';
import { useEffect, useState, type ReactNode } from 'react';
import { Button, Image, View } from 'react-native';

import { api, API_URL } from '../api/client';
import { authStore } from '../auth/store';
import { go, goNext, loadMe, nextStep, ONBOARDING_STEPS, type Step } from '../onboarding/flow';
import { uploadPhoto, type PhotoPath } from '../onboarding/photos';
import { consentStore } from '../onboarding/store';
import { ApiError, unwrap, useSubmit } from '../onboarding/submit';
import { ErrorText, Page, styles } from '../onboarding/ui';

type Props = {
  step: Step;
  path: PhotoPath;
  max: number;
  intro: string;
  children?: ReactNode;
};

type Photo = { id: number; url: string };

export function PhotoStep({ step, path, max, intro, children }: Props) {
  const [photos, setPhotos] = useState<Photo[]>([]);
  // The server says when there are enough, counting photos added on an earlier visit.
  const [done, setDone] = useState(false);
  const { busy, failure, submit } = useSubmit(step);

  const reached = (furthest: string | null) =>
    ONBOARDING_STEPS.indexOf(furthest as Step) >= ONBOARDING_STEPS.indexOf(step);

  useEffect(() => {
    loadMe().then(
      ({ me }) => setDone(reached(me.onboarding_step)),
      () => {},
    );
  }, []); // once, on opening

  async function skipInterestPhotos() {
    const { me, state } = await loadMe();
    consentStore.setState({ userId: me.id, photo_analysis: false });
    go(nextStep(step, { ...state, photo_analysis: false }));
  }

  const add = () =>
    submit(async () => {
      const picked = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ['images'],
        allowsMultipleSelection: true,
        selectionLimit: max - photos.length,
        quality: 1,
      });
      if (picked.canceled) return;
      for (const asset of picked.assets.slice(0, max - photos.length)) {
        try {
          const photo = await uploadPhoto(path, asset.uri);
          setPhotos((all) => [...all, photo as Photo]);
        } catch (error) {
          if (error instanceof ApiError && error.status === 403) return skipInterestPhotos();
          if (error instanceof ApiError && error.status === 409) setDone(true); // already full
          throw error;
        }
        const { me } = await loadMe();
        setDone(reached(me.onboarding_step));
      }
    });

  const remove = (id: number) =>
    submit(async () => {
      const params = { path: { photo_id: id } };
      unwrap(
        path === '/me/profile-photos'
          ? await api.DELETE('/me/profile-photos/{photo_id}', { params })
          : await api.DELETE('/me/interest-photos/{photo_id}', { params }),
      );
      setPhotos((all) => all.filter((photo) => photo.id !== id));
    });

  const headers = { Authorization: `Bearer ${authStore.getState().token}` };
  return (
    <Page intro={intro}>
      <View style={styles.row}>
        {photos.map((photo) => (
          <View key={photo.id}>
            <Image
              accessibilityLabel="Your photo"
              source={{ uri: `${API_URL}${photo.url}`, headers }}
              style={{ borderRadius: 8, height: 100, width: 100 }}
            />
            <Button title="Remove" disabled={busy} onPress={() => remove(photo.id)} />
          </View>
        ))}
      </View>
      <Button title={busy ? 'Working…' : 'Add photos'} disabled={busy || photos.length >= max} onPress={add} />
      <ErrorText>{failure?.message}</ErrorText>
      {children}
      <Button title="Continue" disabled={busy || !done} onPress={() => submit(() => goNext(step))} />
    </Page>
  );
}
