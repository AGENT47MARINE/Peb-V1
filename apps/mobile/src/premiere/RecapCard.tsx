/** The recap: moments and a question. No score and no verdict. */
import { StyleSheet, Text, View } from 'react-native';

import type { Recap, ReactionKind, Them } from '../api/premiere';
import { AiPersonaBadge } from '../components/AiPersonaBadge';
import { ReportButton } from '../components/ReportButton';
import { card } from '../components/TrailerCard';
import { Heading } from '../onboarding/ui';
import type { Turn } from '../realtime/dateStream';
import { REACTIONS } from './ReactionBar';

type Props = {
  recap: Recap;
  /** The premiere's date id: what a report of the question names. */
  dateId: number;
  /** The premiere's lines: they say whose agent spoke, and what a report names. */
  turns: Turn[];
  them: Them;
};

export function RecapCard({ recap, dateId, turns, them }: Props) {
  return (
    <View testID="recap" style={card.box}>
      <Heading>Your moments</Heading>
      {recap.moments.map((moment) => {
        const turn = turns.find((t) => t.idx === moment.turn_idx);
        const theirs = turn && turn.speaker !== turn.you;
        const kinds = Object.keys(moment.reactions) as ReactionKind[];
        return (
          <View key={moment.turn_idx} style={local.moment}>
            <Text style={local.speaker}>{moment.speaker_name || 'Someone'}</Text>
            {theirs && them.is_synthetic && <AiPersonaBadge />}
            <Text style={card.line}>{moment.text}</Text>
            {kinds.length > 0 && (
              <View style={local.kinds}>
                {kinds.map((kind) => (
                  <Text key={kind}>{REACTIONS[kind]}</Text>
                ))}
              </View>
            )}
            {turn && <ReportButton targetKind="turn" targetId={turn.id} />}
          </View>
        );
      })}
      {recap.ask_in_person !== null && (
        <View testID="ask-in-person" style={local.moment}>
          <Heading>Ask them in person</Heading>
          <Text>{recap.ask_in_person}</Text>
          <ReportButton targetKind="recap" targetId={dateId} />
        </View>
      )}
    </View>
  );
}

const local = StyleSheet.create({
  moment: { gap: 4 },
  speaker: { fontSize: 12, fontWeight: '600' },
  kinds: { flexDirection: 'row', gap: 8 },
});
