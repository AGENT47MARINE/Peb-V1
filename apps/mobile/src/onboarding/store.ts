import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';

type Consent = { userId: number | null; photo_analysis: boolean };

/**
 * Whether photo analysis was allowed, as this phone last sent it. The flow reads `GET /me`
 * instead. Kept for one user, so that someone else signing in does not inherit it.
 */
export const consentStore = create<Consent>()(
  persist((): Consent => ({ userId: null, photo_analysis: true }), {
    name: 'pebblin-consents',
    storage: createJSONStorage(() => ({
      getItem: (key) => SecureStore.getItemAsync(key).catch(() => null),
      setItem: (key, value) => SecureStore.setItemAsync(key, value),
      removeItem: (key) => SecureStore.deleteItemAsync(key),
    })),
  }),
);
