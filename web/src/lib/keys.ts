import { useEffect, useRef } from "react";

type Keys = Record<string, (event: KeyboardEvent) => void>;

const typing = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || target.matches("input:not([type=checkbox]), textarea, select"));

const covered = () =>
  document.querySelector('[role="dialog"][data-state="open"], [role="menu"][data-state="open"]') !== null;

/** Single-key shortcuts. Off while typing and while a dialog or menu is open. */
export function useKeys(keys: Keys, enabled = true) {
  const latest = useRef(keys);
  useEffect(() => {
    latest.current = keys;
  });
  useEffect(() => {
    if (!enabled) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (typing(event.target) || covered()) return;
      const run = latest.current[event.key.length === 1 ? event.key.toLowerCase() : event.key];
      if (!run) return;
      event.preventDefault();
      run(event);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled]);
}

/** Enter and Space on a focused button or link belong to that button. */
export const onControl = (event: KeyboardEvent) =>
  event.target instanceof HTMLElement && event.target.closest("button, a, [role=checkbox], [role=switch]") !== null;

export const SHORTCUTS: [group: string, keys: [key: string, what: string][]][] = [
  ["Everywhere", [["Ctrl K", "Search and commands"], ["/", "Search this list"], ["?", "Show this list"], ["Esc", "Close"]]],
  ["Lists", [["J", "Next row"], ["K", "Previous row"], ["Enter", "Open"], ["X", "Select row"]]],
  ["Review", [["1", "Dofollow"], ["2", "Nofollow"], ["3", "Mixed"], ["4", "Unknown"], ["S", "Skip"], ["Z", "Undo"]]],
];
