"use client";

import { useCallback, useEffect, useSyncExternalStore } from "react";

import { THEME_KEY, type ThemeChoice } from "@/lib/theme";

const listeners = new Set<() => void>();
const DARK_QUERY = "(prefers-color-scheme: dark)";

function readChoice(): ThemeChoice {
  try {
    const value = localStorage.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener); // another tab changed it
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

/**
 * Puts the `dark` class on <html> (same rule as THEME_SCRIPT). Colour transitions are switched off
 * for that moment: otherwise every button fades between the two themes and, for a moment, can show
 * the new text colour on the old background.
 */
function apply(choice: ThemeChoice) {
  const root = document.documentElement;
  const dark = choice === "dark" || (choice === "system" && window.matchMedia(DARK_QUERY).matches);
  if (root.classList.contains("dark") === dark) return;
  root.classList.add("theme-switching");
  root.classList.toggle("dark", dark);
  void root.offsetHeight; // apply the new colours now, while transitions are off
  requestAnimationFrame(() => root.classList.remove("theme-switching"));
}

/** The saved choice and a setter. On the server (and in the first render) the choice is "system". */
export function useTheme(): { choice: ThemeChoice; setChoice: (choice: ThemeChoice) => void; resolved: "light" | "dark" } {
  const choice = useSyncExternalStore(subscribe, readChoice, () => "system" as ThemeChoice);
  const systemDark = useSyncExternalStore(subscribeSystem, () => window.matchMedia(DARK_QUERY).matches, () => false);

  // Keep <html> in sync: another tab changed it, or "system" and the OS switched.
  useEffect(() => apply(choice), [choice, systemDark]);

  const setChoice = useCallback((next: ThemeChoice) => {
    try {
      if (next === "system") localStorage.removeItem(THEME_KEY);
      else localStorage.setItem(THEME_KEY, next);
    } catch {
      // private mode: the choice just isn't remembered
    }
    apply(next);
    listeners.forEach((l) => l());
  }, []);

  const resolved = choice === "system" ? (systemDark ? "dark" : "light") : choice;
  return { choice, setChoice, resolved };
}

function subscribeSystem(listener: () => void): () => void {
  const query = window.matchMedia(DARK_QUERY);
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
}
