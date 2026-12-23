import { Stack } from 'expo-router';

import { DevMenu } from '../../src/components/DevMenu';

export default function MainLayout() {
  return <Stack screenOptions={{ headerTitle: () => <DevMenu title="PEBBLIN" /> }} />;
}
