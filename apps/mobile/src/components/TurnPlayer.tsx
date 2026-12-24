import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Turn } from '../realtime/dateStream';
import { AiPersonaBadge } from './AiPersonaBadge';
import { ReportButton } from './ReportButton';

const TYPING_MS = 1_200;

type Props = {
  turns: Turn[];
  /** More turns may still arrive. */
  stream: boolean;
  /** The time between one line and the next. */
  pace?: number;
  otherName: string;
  otherIsSynthetic: boolean;
  onLongPressOwnLine?(turn: Turn): void;
  /** Every line of a finished date has been shown. */
  onFinished?(): void;
  /** How many lines to show, when someone else keeps the time (Watch together). */
  count?: number;
  onPressLine?(turn: Turn): void;
  /** Shown under a line, once the line is. */
  below?(turn: Turn): ReactNode;
};

/** Plays a date back line by line, each after a typing indicator. */
export function TurnPlayer(props: Props) {
  const { turns, stream, pace = 3500, otherIsSynthetic, count } = props;
  const otherName = props.otherName || 'Someone';
  const [shown, setShown] = useState(0);
  const [typing, setTyping] = useState(false);
  const lastAt = useRef(0);
  const paced = count !== undefined;
  const visible = count ?? shown;
  const waiting = visible < turns.length;

  useEffect(() => {
    if (!waiting || paced) return;
    const rest = shown === 0 ? 0 : Math.max(0, pace - TYPING_MS - (Date.now() - lastAt.current));
    let next: ReturnType<typeof setTimeout>;
    const start = setTimeout(() => {
      setTyping(true);
      next = setTimeout(() => {
        lastAt.current = Date.now();
        setTyping(false);
        setShown(shown + 1);
      }, TYPING_MS);
    }, rest);
    return () => {
      clearTimeout(start);
      clearTimeout(next);
    };
  }, [shown, waiting, paced, pace]);

  const finished = !stream && !waiting;
  const onFinished = props.onFinished;
  useEffect(() => {
    if (finished) onFinished?.();
  }, [finished, onFinished]);

  return (
    <View style={styles.lines}>
      {turns.slice(0, visible).map((turn) => {
        const own = turn.speaker === turn.you;
        return (
          // The report link sits beside the line: inside it, a screen reader could not reach it.
          <View
            key={turn.idx}
            testID={`line-${turn.idx}`}
            style={[styles.turn, own ? styles.ownSide : styles.otherSide]}>
            <Pressable
              style={[styles.line, own ? styles.own : styles.other]}
              accessibilityHint={
                own && props.onLongPressOwnLine
                  ? "Long press to say that's not you"
                  : props.onPressLine && !turn.withheld
                    ? 'Tap to react'
                    : undefined
              }
              onPress={
                props.onPressLine && !turn.withheld ? () => props.onPressLine?.(turn) : undefined
              }
              onLongPress={own ? () => props.onLongPressOwnLine?.(turn) : undefined}>
              <Text style={styles.speaker}>{own ? 'Your agent' : otherName}</Text>
              {!own && otherIsSynthetic && <AiPersonaBadge />}
              <Text style={styles.text}>{turn.text}</Text>
              {turn.flagged && <Text style={styles.flag}>not confirmed: ask them</Text>}
            </Pressable>
            <ReportButton targetKind="turn" targetId={turn.id} />
            {props.below?.(turn)}
          </View>
        );
      })}
      {(typing || (stream && waiting === paced)) && (
        <Text testID="typing" accessibilityLabel="Typing" style={styles.typing}>
          • • •
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  lines: { gap: 12 },
  turn: { gap: 4, maxWidth: '85%' },
  ownSide: { alignSelf: 'flex-end' },
  otherSide: { alignSelf: 'flex-start' },
  line: { borderRadius: 12, gap: 4, padding: 12 },
  own: { backgroundColor: '#e3f2fd' },
  other: { backgroundColor: '#f1f1f1' },
  speaker: { fontSize: 12, fontWeight: '600' },
  text: { fontSize: 16, lineHeight: 22 },
  flag: { color: '#8a5a00', fontSize: 12 },
  typing: { color: '#666', fontSize: 18 },
});
