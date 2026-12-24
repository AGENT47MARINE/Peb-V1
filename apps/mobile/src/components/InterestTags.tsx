/** The tags read from interest photos, to accept or reject, and others to add by hand. */
import { useCallback, useState } from 'react';
import { Button, Text, View } from 'react-native';

import { api } from '../api/client';
import type { components } from '../api/schema';
import { usePoll } from '../realtime/foreground';
import { useBank } from '../onboarding/bank';
import { unwrap, useSubmit } from '../onboarding/submit';
import { Chip, ErrorText, Field, Heading, styles } from '../onboarding/ui';

type MyTag = components['schemas']['MyTag'];

const POLL_MS = 3_000; // tagging runs on the laptop after each upload
const MATCHES_SHOWN = 8;

export function InterestTags() {
  const [tags, setTags] = useState<MyTag[]>([]);
  const [search, setSearch] = useState('');
  const { busy, failure, submit } = useSubmit('interest-photos');
  const taxonomy = useBank(() => api.GET('/taxonomy'));

  const refresh = useCallback(() => {
    api.GET('/me/tags').then(
      ({ data }) => data && setTags(data),
      () => {}, // the next poll tries again
    );
  }, []);
  usePoll(refresh, POLL_MS);

  const review = (tag: MyTag) =>
    submit(async () => {
      unwrap(
        await api.PATCH('/me/tags/{photo_tag_id}', {
          params: { path: { photo_tag_id: tag.id } },
          body: { status: tag.status === 'accepted' ? 'rejected' : 'accepted' },
        }),
      );
      refresh();
    });

  const add = (tag_id: string) =>
    submit(async () => {
      unwrap(await api.POST('/me/tags', { body: { tag_id } }));
      setSearch('');
      refresh();
    });

  const words = search.trim().toLowerCase();
  const matches = words
    ? (taxonomy.data ?? []).filter((tag) => tag.label.toLowerCase().includes(words)).slice(0, MATCHES_SHOWN)
    : [];

  return (
    <View style={styles.field}>
      <Heading>Your interests</Heading>
      <Text>Tap a tag to keep it, and again to drop it. Only kept tags are used.</Text>
      <View style={styles.row}>
        {tags.map((tag) => (
          <Chip
            key={tag.tag_id}
            label={tag.status === 'rejected' ? `${tag.label} (dropped)` : tag.label}
            selected={tag.status === 'accepted'}
            disabled={busy}
            onPress={() => review(tag)}
          />
        ))}
      </View>
      <Field label="Add an interest" value={search} onChangeText={setSearch} autoCorrect={false} />
      <View style={styles.row}>
        {matches.map((tag) => (
          <Chip key={tag.id} label={`+ ${tag.label}`} disabled={busy} onPress={() => add(tag.id)} />
        ))}
      </View>
      {taxonomy.failed}
      <ErrorText>{failure?.message}</ErrorText>
    </View>
  );
}
