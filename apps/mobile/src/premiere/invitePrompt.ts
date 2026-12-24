/** A prompt for an invite to watch together, wherever in the app its guest is. */
import { router } from 'expo-router';
import { Alert } from 'react-native';

import { getPremiere } from '../api/premiere';
import { onActivity } from '../realtime/events';
import type { Activity } from '../realtime/feed';

export function startInvitePrompt(): () => void {
  return onActivity(({ data }) => {
    const { kind, payload } = data as Activity;
    if (kind !== 'watch_invite' || typeof payload?.date_id !== 'number') return;
    const id = payload.date_id;
    // Events are replayed after a reconnect, so ask whether this one still stands.
    getPremiere(id).then(
      ({ them, session }) => {
        if (session?.status !== 'inviting' || session.by !== 'them') return;
        Alert.alert("You're invited to watch together", them.first_name, [
          { text: 'Not now', style: 'cancel' },
          {
            text: 'Open',
            onPress: () => router.navigate({ pathname: '/premiere/[id]', params: { id } }),
          },
        ]);
      },
      () => {}, // gone, or offline: the activity tab still lists it
    );
  });
}
