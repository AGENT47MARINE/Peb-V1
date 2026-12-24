import { useFocusEffect } from 'expo-router';
import { useCallback } from 'react';
import { AppState } from 'react-native';

/**
 * Runs `effect` while this screen is focused and the app is in the foreground, and its
 * cleanup when either stops. Pass a stable function (`useCallback`).
 */
export function useForegroundEffect(effect: () => (() => void) | void) {
  useFocusEffect(
    useCallback(() => {
      let stop: (() => void) | undefined;
      const start = () => {
        stop ??= effect() ?? (() => {});
      };
      const halt = () => {
        stop?.();
        stop = undefined;
      };
      const subscription = AppState.addEventListener('change', (state) => {
        if (state === 'active') start();
        if (state === 'background') halt();
      });
      if (AppState.currentState !== 'background') start();
      return () => {
        subscription.remove();
        halt();
      };
    }, [effect]),
  );
}

/** Calls `poll` now and every `ms`, only while the screen is in front. */
export function usePoll(poll: () => void, ms: number) {
  useForegroundEffect(
    useCallback(() => {
      poll();
      const timer = setInterval(poll, ms);
      return () => clearInterval(timer);
    }, [poll, ms]),
  );
}
