import { Tabs } from 'expo-router/js-tabs';

import { DevMenu } from '../../src/components/DevMenu';

export default function MainLayout() {
  return (
    <Tabs
      screenOptions={{
        headerTitle: () => <DevMenu title="PEBBLIN" />,
        // Words only: the app has no icon set.
        tabBarIcon: () => null,
        tabBarIconStyle: { display: 'none' },
      }}>
      <Tabs.Screen name="index" options={{ href: null }} />
      <Tabs.Screen name="drop" options={{ title: 'Drop' }} />
      <Tabs.Screen name="likes" options={{ title: 'Likes you' }} />
      <Tabs.Screen name="chats" options={{ title: 'Chats' }} />
      <Tabs.Screen name="activity" options={{ title: 'Activity' }} />
      <Tabs.Screen name="profile" options={{ title: 'Profile' }} />
    </Tabs>
  );
}
