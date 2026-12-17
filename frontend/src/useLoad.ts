import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

interface Loaded<T> {
  key: string;
  data: T | null;
  error: Error | null;
}

export function useLoad<T>(path: string | null, deps: unknown[] = []): { data: T | null; error: Error | null; loading: boolean; reload: () => void } {
  const [n, setN] = useState(0);
  const key = `${path}|${n}|${JSON.stringify(deps)}`;
  const [state, setState] = useState<Loaded<T>>({ key: "", data: null, error: null });
  const reload = useCallback(() => setN((x) => x + 1), []);
  useEffect(() => {
    if (!path) return;
    let live = true;
    api
      .get<T>(path)
      .then((d) => live && setState({ key, data: d, error: null }))
      .catch((e: Error) => live && setState((s) => ({ key, data: s.data, error: e })));
    return () => {
      live = false;
    };
  }, [key, path]);
  return { data: state.data, error: state.error, loading: !!path && state.key !== key, reload };
}

export function usePoll<T extends { status: string }>(path: string | null, done: (d: T) => boolean, intervalMs = 2500): { data: T | null; error: Error | null } {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: Error | null }>({ path: null, data: null, error: null });
  useEffect(() => {
    if (!path) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = () => {
      api
        .get<T>(path)
        .then((d) => {
          if (!live) return;
          setState({ path, data: d, error: null });
          if (!done(d)) timer = setTimeout(tick, intervalMs);
        })
        .catch((e: Error) => live && setState({ path, data: null, error: e }));
    };
    tick();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);
  return state.path === path ? { data: state.data, error: state.error } : { data: null, error: null };
}
