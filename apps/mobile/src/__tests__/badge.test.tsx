import { render } from '@testing-library/react-native';

import { AiPersonaBadge } from '../components/AiPersonaBadge';
import { Avatar } from '../components/Avatar';

test('badge text', async () => {
  const { getByText } = await render(<AiPersonaBadge />);
  expect(getByText('AI persona')).toBeTruthy();
});

test('avatar is drawn locally and depends only on the seed', async () => {
  const draw = async (seed: string) => JSON.stringify((await render(<Avatar seed={seed} />)).toJSON());
  const first = await draw('asha');
  expect(first).toContain('RNSVG');
  expect(await draw('asha')).toBe(first);
  expect(await draw('ravi')).not.toBe(first);
});
