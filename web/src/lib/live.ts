import type { QueryClient } from "@tanstack/react-query";
import type { Overview } from "../api/client";
import { createStore } from "./store";

/** `at` = when the data on the screen was last confirmed by the server. */
export const connection = createStore<{ state: "connecting" | "live" | "lost"; at: number | null }>({
  state: "connecting",
  at: null,
});

const SILENCE = 25_000; // the server says something at least every 10 s
const RETRY = 3_000;
const REFRESH = 1_500; // while a run is busy, lists are refreshed at most this often

/** Everything that, when it changes, makes the lists on screen out of date. */
const fingerprint = (o: Overview) =>
  JSON.stringify([o.last_log_id, o.pipeline, o.review, o.run?.status, o.run?.finished, o.run?.total]);

export function connect(client: QueryClient): () => void {
  let source: EventSource | null = null;
  let timer = 0;
  let watchdog = 0;
  let pending = 0;
  let last = "";

  const refresh = () => {
    if (pending) return;
    pending = window.setTimeout(() => {
      pending = 0;
      for (const key of ["sites", "site", "runs", "run", "facets"]) {
        void client.invalidateQueries({ queryKey: [key] });
      }
    }, REFRESH);
  };
  const heard = () => {
    connection.set({ state: "live", at: Date.now() });
    clearTimeout(watchdog);
    watchdog = window.setTimeout(lost, SILENCE);
  };
  const lost = () => {
    source?.close();
    clearTimeout(watchdog);
    clearTimeout(timer);
    connection.set({ state: "lost", at: connection.get().at });
    void client.invalidateQueries({ queryKey: ["session"] }); // or was it the login that ended?
    timer = window.setTimeout(open, RETRY);
  };
  const open = () => {
    source?.close();
    source = new EventSource("/api/events");
    source.addEventListener("ping", heard);
    source.addEventListener("overview", (event) => {
      heard();
      const data = JSON.parse(event.data as string) as Overview;
      client.setQueryData(["overview"], data);
      const now = fingerprint(data);
      if (last && now !== last) refresh();
      last = now;
    });
    // EventSource gives up on some errors, so every error is handled here
    source.onerror = lost;
  };
  open();
  return () => {
    source?.close();
    [timer, watchdog, pending].forEach(clearTimeout);
  };
}
