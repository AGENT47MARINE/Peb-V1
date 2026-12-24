/** A chat between two people, or with an AI persona (spec 5.7). */
import { router, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useRef, useState, type ComponentRef } from 'react';
import {
  Alert,
  Button,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';

import {
  block,
  getChat,
  getChats,
  getMessages,
  MAX_BODY,
  postMessage,
  unmatch,
  type ChatView,
  type Message,
} from '../../src/api/chat';
import {
  getLines,
  getPremiere,
  getRecap,
  type PremiereView,
  type Recap,
} from '../../src/api/premiere';
import { PersonHeader } from '../../src/components/PersonHeader';
import { ReportButton } from '../../src/components/ReportButton';
import { card } from '../../src/components/TrailerCard';
import { ApiError, useSubmit } from '../../src/onboarding/submit';
import { Toast } from '../../src/onboarding/toast';
import { ErrorText, styles } from '../../src/onboarding/ui';
import { RecapCard } from '../../src/premiere/RecapCard';
import type { Turn } from '../../src/realtime/dateStream';
import { onActivity } from '../../src/realtime/events';
import { usePoll } from '../../src/realtime/foreground';

const MESSAGES_MS = 3_000;
const PREMIERE_MS = 10_000;

const PERSON_REASONS = [
  'Rude or unsafe',
  'Pretending to be someone else',
  'Shares private details',
  'Something else',
];

type Card = { dateId: number; view: PremiereView; recap?: Recap; turns: Turn[] };

export default function Chat() {
  const id = Number(useLocalSearchParams<{ id: string }>().id);
  const [chat, setChat] = useState<ChatView>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [premiere, setPremiere] = useState<Card | null>(null);
  const [gone, setGone] = useState(false);
  const [offline, setOffline] = useState(false);
  const [draft, setDraft] = useState('');
  const last = useRef(0);
  // A closed or missing chat changes no more, so there is nothing left to ask for.
  const over = useRef(false);
  const lines = useRef<{ dateId: number; turns: Turn[] } | null>(null);
  const scroll = useRef<ComponentRef<typeof ScrollView>>(null);
  const { busy, failure, submit } = useSubmit('consents');

  const load = useCallback(async () => {
    if (over.current) return;
    try {
      const view = await getChat(id);
      const fresh = await getMessages(id, last.current);
      if (fresh.length) {
        last.current = Math.max(last.current, fresh[fresh.length - 1].id);
        setMessages((seen) => [...seen, ...fresh.filter((m) => seen.every((s) => s.id !== m.id))]);
      }
      over.current = view.status === 'closed';
      setChat(view);
      setOffline(false);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        over.current = true;
        setGone(true);
      } else setOffline(true);
    }
  }, [id]);

  const loadPremiere = useCallback(async () => {
    if (over.current) return;
    try {
      const listed = (await getChats()).find((c) => c.chat_id === id)?.premiere;
      if (!listed || listed.status === 'unavailable') return setPremiere(null);
      const dateId = listed.date_id;
      const view = await getPremiere(dateId);
      let recap: Recap | undefined;
      let turns: Turn[] = [];
      if (view.status === 'ready') {
        recap = await getRecap(dateId).catch((error) => {
          if (error instanceof ApiError && error.status === 409) return undefined; // not yet
          throw error;
        });
        if (recap) {
          if (lines.current?.dateId !== dateId) {
            lines.current = { dateId, turns: (await getLines(dateId)).turns };
          }
          turns = lines.current.turns;
        }
      }
      setPremiere({ dateId, view, recap, turns });
    } catch (error) {
      if (error instanceof ApiError && error.status === 410) setPremiere(null);
      // Otherwise offline: the card stays as it was.
    }
  }, [id]);

  usePoll(load, MESSAGES_MS);
  usePoll(loadPremiere, PREMIERE_MS);
  useEffect(
    () =>
      onActivity(() => {
        void load();
        void loadPremiere();
      }),
    [load, loadPremiere],
  );

  const send = () => {
    const body = draft.trim();
    if (!body) return;
    void submit(async () => {
      try {
        await postMessage(id, body);
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) return load(); // it has ended
        throw error;
      }
      setDraft('');
      await load();
    });
  };

  /** Block and unmatch are both final, so each is asked about first. */
  const confirm = (action: 'Unmatch' | 'Block', warning: string, work: () => Promise<unknown>) =>
    Alert.alert(`${action}?`, warning, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: action,
        style: 'destructive',
        onPress: () =>
          void submit(async () => {
            await work();
            over.current = true;
            router.dismissTo('/chats');
          }),
      },
    ]);

  if (gone) {
    return (
      <View style={styles.page}>
        <Text>This chat isn't available</Text>
        <Button title="Back to chats" onPress={() => router.dismissTo('/chats')} />
      </View>
    );
  }

  const other = chat?.other;
  const name = other?.first_name ?? 'Someone';
  const open = chat?.status === 'open';
  const suggest = open && chat.icebreaker && messages.every((m) => m.sender !== 'me');

  return (
    <KeyboardAvoidingView
      style={local.screen}
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
      <ScrollView
        ref={scroll}
        contentContainerStyle={local.thread}
        keyboardShouldPersistTaps="handled"
        onContentSizeChange={() => scroll.current?.scrollToEnd({ animated: false })}>
        {offline && <ErrorText>Can't reach the server</ErrorText>}
        {other && (
          <>
            <PersonHeader person={{ ...other, user_id: other.id, first_name: name }} />
            {chat.is_practice && <Text style={local.note}>Practice chat with an AI persona</Text>}
            <View style={styles.row}>
              {open && (
                <Button
                  title="Unmatch"
                  color="#666"
                  disabled={busy}
                  onPress={() =>
                    confirm('Unmatch', `This ends your chat with ${name} for good.`, () =>
                      unmatch(id),
                    )
                  }
                />
              )}
              <Button
                title="Block"
                color="#b00020"
                disabled={busy}
                onPress={() =>
                  confirm(
                    'Block',
                    `You and ${name} won't see each other again. This can't be undone.`,
                    () => block(other.id),
                  )
                }
              />
            </View>
            <ReportButton
              targetKind="user"
              targetId={other.id}
              label={`Report ${name}`}
              reasons={PERSON_REASONS}
            />
          </>
        )}
        {open && premiere && (
          <>
            <Pressable
              accessibilityRole="button"
              style={card.box}
              onPress={() =>
                router.push({ pathname: '/premiere/[id]', params: { id: premiere.dateId } })
              }>
              <Text style={card.ready}>
                {premiere.view.status === 'ready'
                  ? `Your agents went on a date: ${premiere.view.title}`
                  : `Your agents are still on their date, about ${premiere.view.eta_min} min`}
              </Text>
            </Pressable>
            {premiere.recap && (
              <RecapCard recap={premiere.recap} turns={premiere.turns} them={premiere.view.them} />
            )}
          </>
        )}
        {messages.map((message) => (
          <View
            key={message.id}
            style={[local.bubble, message.sender === 'me' ? local.mine : local.theirs]}>
            <Text style={local.body}>{message.body}</Text>
            {message.is_ai && <ReportButton targetKind="persona_reply" targetId={message.id} />}
          </View>
        ))}
        {chat?.status === 'closed' && <Text style={local.note}>This chat has ended</Text>}
      </ScrollView>
      {open && (
        <View style={local.composer}>
          {suggest && (
            <Pressable
              accessibilityRole="button"
              accessibilityHint="Puts it in the message box"
              style={local.suggestion}
              onPress={() => setDraft(chat.icebreaker!)}>
              <Text style={local.note}>Suggested first message</Text>
              <Text>{chat.icebreaker}</Text>
            </Pressable>
          )}
          <ErrorText>{failure?.message}</ErrorText>
          <View style={local.entry}>
            <TextInput
              accessibilityLabel="Message"
              style={[styles.input, local.input]}
              value={draft}
              onChangeText={setDraft}
              maxLength={MAX_BODY}
              multiline
            />
            <Button title="Send" disabled={busy || !draft.trim()} onPress={send} />
          </View>
        </View>
      )}
      <Toast />
    </KeyboardAvoidingView>
  );
}

// No percentage widths: the app renders no "%" anywhere near a person.
const local = StyleSheet.create({
  screen: { flex: 1 },
  thread: { gap: 12, padding: 16 },
  note: { color: '#4527a0', fontSize: 12 },
  bubble: { borderRadius: 12, gap: 4, padding: 12 },
  mine: { alignSelf: 'flex-end', backgroundColor: '#e3f2fd', marginLeft: 40 },
  theirs: { alignSelf: 'flex-start', backgroundColor: '#f1f1f1', marginRight: 40 },
  body: { fontSize: 16, lineHeight: 22 },
  composer: { borderTopColor: '#ccc', borderTopWidth: 1, gap: 8, padding: 12 },
  suggestion: { borderColor: '#4527a0', borderRadius: 12, borderWidth: 1, gap: 4, padding: 10 },
  entry: { alignItems: 'flex-end', flexDirection: 'row', gap: 8 },
  input: { flex: 1, maxHeight: 120 },
});
