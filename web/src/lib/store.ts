import { useSyncExternalStore } from "react";

/** A value that several parts of the page share. */
export function createStore<T>(initial: T) {
  let value = initial;
  const watchers = new Set<() => void>();
  const watch = (w: () => void) => {
    watchers.add(w);
    return () => watchers.delete(w);
  };
  return {
    get: () => value,
    set(next: T) {
      if (Object.is(next, value)) return;
      value = next;
      watchers.forEach((w) => w());
    },
    use: () => useSyncExternalStore(watch, () => value),
  };
}

/** Which window is open on top of the page. */
export const overlay = createStore<null | "start" | "commands" | "shortcuts">(null);
export const navOpen = createStore(false);
