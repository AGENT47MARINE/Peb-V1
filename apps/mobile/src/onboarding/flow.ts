/** The order of onboarding, and where to go next. The server keeps the same order. */
import { router, type Href } from 'expo-router';

import { api } from '../api/client';
import { unwrap } from '../api/result'; // not from submit.ts, which imports this file
import type { components } from '../api/schema';

export const ONBOARDING_STEPS = [
  'consents',
  'basics',
  'location',
  'profile-photos',
  'interest-photos',
  'prompts',
  'quickfire',
  'dealbreakers',
  'share',
  'practice',
  'date-card',
] as const;

export type Step = (typeof ONBOARDING_STEPS)[number];

export type FlowState = { photo_analysis: boolean; ai_mode: string };

const skipped = (step: Step, state: FlowState) =>
  (step === 'interest-photos' && !state.photo_analysis) ||
  (step === 'practice' && state.ai_mode === 'off');

/** The step after `current` that this user has to do. The last step stays the last. */
export function nextStep(current: Step, state: FlowState): Step {
  const later = ONBOARDING_STEPS.slice(ONBOARDING_STEPS.indexOf(current) + 1);
  return later.find((step) => !skipped(step, state)) ?? 'date-card';
}

export const go = (step: Step) => router.replace(`/${step}` as Href);

export type Me = components['schemas']['Me'];

/** `GET /me`, with what the flow needs to know about the user's choices. */
export async function loadMe(): Promise<{ me: Me; state: FlowState }> {
  const me = unwrap(await api.GET('/me'));
  return { me, state: { photo_analysis: me.photo_analysis, ai_mode: me.ai_mode } };
}

/** The screen to open for a user whose furthest finished step is `done`. */
export function resumeStep(done: string | null, state: FlowState): Step {
  return done ? nextStep(done as Step, state) : 'consents';
}

export type PracticeDate = { id: number; persona: { first_name: string; is_synthetic: boolean } };

/**
 * The practice date to go back to, if one is still running and is what onboarding waits for.
 * A finished user can have one running too (a redo): they are left alone.
 */
export function runningPractice(me: Me, state: FlowState): PracticeDate | null {
  if (me.practice_date_id === null || resumeStep(me.onboarding_step, state) !== 'practice') {
    return null;
  }
  // Practice partners are always AI personas, so one the server did not name is badged too.
  const persona = me.practice_persona ?? { first_name: '', is_synthetic: true };
  return { id: me.practice_date_id, persona };
}

export async function goNext(current: Step): Promise<void> {
  const { state } = await loadMe();
  go(nextStep(current, state));
}
