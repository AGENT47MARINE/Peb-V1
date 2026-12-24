/** The order of onboarding, and where to go next. The server keeps the same order. */
import { router, type Href } from 'expo-router';

import { api } from '../api/client';
import { consentStore } from './store';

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

export type Me = { id: number; ai_mode: string; onboarding_step: string | null; onboarding_complete: boolean };

/** `GET /me`, with what the flow needs to know about the user's choices. */
export async function loadMe(): Promise<{ me: Me; state: FlowState }> {
  const { data: me } = await api.GET('/me');
  if (!me) throw new Error('GET /me failed');
  const stored = consentStore.getState();
  const photo_analysis = stored.userId === me.id ? stored.photo_analysis : true;
  return { me, state: { photo_analysis, ai_mode: me.ai_mode } };
}

/** The screen to open for a user whose furthest finished step is `done`. */
export function resumeStep(done: string | null, state: FlowState): Step {
  return done ? nextStep(done as Step, state) : 'consents';
}

export async function goNext(current: Step): Promise<void> {
  const { state } = await loadMe();
  go(nextStep(current, state));
}
