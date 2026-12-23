import { createStore } from "./store";

/** Kept in this browser only. public/theme.js applies it before the page is drawn. */
export type Theme = "system" | "light" | "dark";
export const THEMES: Record<Theme, string> = { system: "System", light: "Light", dark: "Dark" };

const root = document.documentElement;
export const theme = createStore<Theme>((root.dataset.theme as Theme | undefined) ?? "system");

export function setTheme(next: Theme) {
  if (next === "system") delete root.dataset.theme;
  else root.dataset.theme = next;
  theme.set(next);
  try {
    if (next === "system") localStorage.removeItem("waypost.theme");
    else localStorage.setItem("waypost.theme", next);
  } catch {
    // no storage allowed: it holds until the page is closed
  }
}
