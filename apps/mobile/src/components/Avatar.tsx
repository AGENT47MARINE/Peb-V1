import { createAvatar } from '@dicebear/core';
import * as lorelei from '@dicebear/lorelei'; // CC0 1.0, drawn on the phone
import { useMemo } from 'react';
import { SvgXml } from 'react-native-svg';

export function Avatar({ seed, size = 48 }: { seed: string; size?: number }) {
  const xml = useMemo(() => createAvatar(lorelei, { seed }).toString(), [seed]);
  return <SvgXml xml={xml} width={size} height={size} />;
}
