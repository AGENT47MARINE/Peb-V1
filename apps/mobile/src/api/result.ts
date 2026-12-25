/** A reply's data, or what to tell the user about its failure. */
import { showToast } from '../onboarding/toast';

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
