import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';

type AuthState = {
  token: string | null;
  signIn(token: string): void;
  signOut(): void;
};

/** The session token, kept in the phone's secure storage. */
export const authStore = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      signIn: (token) => set({ token }),
      signOut: () => set({ token: null }),
    }),
    {
      name: 'pebblin-auth',
      storage: createJSONStorage(() => ({
        getItem: (key) => SecureStore.getItemAsync(key).catch(() => null), // unreadable: sign in again
        setItem: (key, value) => SecureStore.setItemAsync(key, value),
        removeItem: (key) => SecureStore.deleteItemAsync(key),
      })),
    },
  ),
);
