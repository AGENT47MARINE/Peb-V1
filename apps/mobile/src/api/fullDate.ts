/** The one way to open `app/date/[id].tsx`: it needs to know who the other person is. */
import type { Href } from 'expo-router';

export type FullDateParams = {
  id: string;
  name: string;
  /** Whether to show the "AI persona" badge. The screen refuses to open without it. */
  synthetic: 'yes' | 'no';
};

type Other = { dateId: number; name: string | null; synthetic: boolean };

export function fullDateHref({ dateId, name, synthetic }: Other): Href {
  const params: FullDateParams = {
    id: String(dateId),
    name: name ?? '',
    synthetic: synthetic ? 'yes' : 'no',
  };
  return { pathname: '/date/[id]', params };
}
