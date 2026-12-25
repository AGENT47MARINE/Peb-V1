/** Sending an onboarding screen: busy state, server errors, and routing on "too early". */
import { useRef, useState } from 'react';

import { api } from '../api/client';
import { ApiError, failureOf, type Failure } from '../api/result';
import { go, type Step } from './flow';

export * from '../api/result';

const TOO_EARLY = [
  'Set your consents first',
  'Finish your basics first',
  'Finish your profile first',
];

/** The server wants an earlier step first: go there. False if there is nowhere to go. */
async function routedToEarlierStep(error: ApiError, current: Step): Promise<boolean> {
  if (error.status !== 409) return false;
  const { message } = error.failure;
  if (message === 'AI dates are turned off') {
    go('date-card');
    return true;
  }
  if (!TOO_EARLY.includes(message)) return false;
  const { data } = await api.GET('/me/readiness');
  const step = data?.missing[0];
  if (!step || step === current) return false;
  go(step);
  return true;
}

/**
 * Busy state and server errors for one action. Onboarding screens name their `step`, to be
 * sent back to an unfinished earlier one; everywhere else leaves it out and just shows
 * what the server said.
 */
export function useSubmit(step?: Step) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const running = useRef(false); // `busy` is not yet set when a second tap lands at once

  async function submit(work: () => Promise<void>) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setFailure(null);
    try {
      await work();
    } catch (error) {
      const routed =
        step && error instanceof ApiError && (await routedToEarlierStep(error, step).catch(() => false));
      if (!routed) setFailure(failureOf(error));
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  return { busy, failure, setFailure, submit };
}
