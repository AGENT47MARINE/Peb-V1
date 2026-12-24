import { useCallback, useEffect, useState } from 'react';
import { Button, View } from 'react-native';

import { ErrorText, styles } from './ui';

/** A fixed list the server holds, loaded once. `failed` offers a retry. */
export function useBank<T>(load: () => Promise<{ data?: T }>) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState(false);

  const reload = useCallback(() => {
    setError(false);
    load().then(
      (result) => (result.data ? setData(result.data) : setError(true)),
      () => setError(true),
    );
  }, []); // `load` is one fixed request

  useEffect(reload, [reload]);

  const failed = error ? (
    <View style={styles.field}>
      <ErrorText>Can't load this. Check that the server is running.</ErrorText>
      <Button title="Retry" onPress={reload} />
    </View>
  ) : null;

  return { data, failed };
}
