/** Sending an onboarding screen: busy state, server errors, and routing on "too early". */
import { useRef, useState } from 'react';

import { api } from '../api/client';
import { go, type Step } from './flow';
import { showToast } from './toast';

export type Failure = { field?: string; message: string };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {
    super(`HTTP ${status}`);
  }

  /** The server's own words. A rejected text also names its field. */
  get failure(): Failure {
    const { field, message, detail } = (this.body ?? {}) as Record<string, unknown>;
    if (typeof message === 'string') return { field: field as string | undefined, message };
    if (typeof detail === 'string') return { message: detail };
    return { message: this.status === 422 ? 'Please check your answers' : 'Something went wrong. Try again.' };
  }
}

/** A failure on the phone itself, before anything was sent. Its message is shown as it is. */
export class PhoneError extends Error {}

/** What to say about an action or load that failed. Only no answer is "Can't reach". */
export function failureOf(error: unknown): Failure {
  if (error instanceof ApiError) return error.failure;
  if (error instanceof PhoneError) return { message: error.message };
  return { message: "Can't reach the server" };
}

type Result<T> = { data?: T; error?: unknown; response: Response };

/** The reply's data, or an `ApiError`. Anything removed from the user's words is toasted. */
export function unwrap<T>({ data, error, response }: Result<T>): T {
  if (!response.ok) throw new ApiError(response.status, error);
  const removed = (data as { removed_notice?: string[] } | undefined)?.removed_notice;
  if (removed?.length) showToast(removed);
  return data as T;
}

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
