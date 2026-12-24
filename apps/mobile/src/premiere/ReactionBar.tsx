/** A line's reactions: everyone's as saved, and the buttons for yours. */
import { StyleSheet, Text, View } from 'react-native';

import type { Reaction, ReactionKind } from '../api/premiere';
import { AiPersonaBadge } from '../components/AiPersonaBadge';
import { Chip, styles } from '../onboarding/ui';

export const REACTIONS: Record<ReactionKind, string> = {
  so_me: 'So me',
  not_me: 'Not me',
  laugh: '😂',
  love: '🥰',
  cringe: '😬',
};

const OWN_LINES_ONLY: ReactionKind[] = ['so_me', 'not_me'];

type Props = {
  /** The line is your own agent's. */
  own: boolean;
  /** This line's reactions. */
  reactions: Reaction[];
  /** The buttons show once the line is tapped. */
  open: boolean;
  busy: boolean;
  onReact(kind: ReactionKind): void;
};

export function ReactionBar({ own, reactions, open, busy, onReact }: Props) {
  const mine = reactions.filter((r) => r.by === 'me').map((r) => r.kind);
  return (
    <View style={[local.bar, own ? local.own : local.other]}>
      {reactions.map((reaction) =>
        reaction.by === 'me' ? (
          <Text key={reaction.id}>{`You: ${REACTIONS[reaction.kind]}`}</Text>
        ) : (
          <View key={reaction.id} style={styles.row}>
            <Text>{`${reaction.them.first_name || 'Someone'}: ${REACTIONS[reaction.kind]}`}</Text>
            {reaction.them.is_synthetic && <AiPersonaBadge />}
          </View>
        ),
      )}
      {open && (
        <View style={styles.row}>
          {(Object.keys(REACTIONS) as ReactionKind[])
            .filter((kind) => own || !OWN_LINES_ONLY.includes(kind))
            .map((kind) => (
              <Chip
                key={kind}
                label={REACTIONS[kind]}
                selected={mine.includes(kind)}
                disabled={busy}
                onPress={() => onReact(kind)}
              />
            ))}
        </View>
      )}
    </View>
  );
}

const local = StyleSheet.create({
  bar: { gap: 4 },
  own: { alignItems: 'flex-end' },
  other: { alignItems: 'flex-start' },
});
