import { useCallback, useEffect, useState } from "react";
import { flushSync } from "react-dom";

export type Theme = "dark" | "light";
const KEY = "persyst-theme";
const REVEAL_MS = 820;
const FADE_MS = 520;

function read(): Theme {
  const attr = document.documentElement.dataset.theme;
  return attr === "light" ? "light" : "dark";
}

function apply(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    // storage unavailable (private mode etc.): theme still applies for this session
  }
}

type ViewTransitionDoc = Document & {
  startViewTransition?: (update: () => void) => { ready: Promise<void> };
};

/**
 * Theme switch. With View Transitions the new theme is revealed as a circle growing out of
 * the toggle (`origin`); browsers without them cross-fade colours; reduced motion = instant.
 */
export function useTheme(): [Theme, (origin?: { x: number; y: number }) => void] {
  const [theme, setTheme] = useState<Theme>(read);
  useEffect(() => apply(theme), [theme]);

  const toggle = useCallback((origin?: { x: number; y: number }) => {
    const next: Theme = read() === "dark" ? "light" : "dark";
    const commit = () => {
      flushSync(() => setTheme(next));
      apply(next);
    };
    const root = document.documentElement;
    const doc = document as ViewTransitionDoc;

    if (prefersReducedMotion()) {
      commit();
      return;
    }
    if (!doc.startViewTransition) {
      root.classList.add("theme-fading");
      commit();
      window.setTimeout(() => root.classList.remove("theme-fading"), FADE_MS);
      return;
    }

    const x = origin?.x ?? window.innerWidth / 2;
    const y = origin?.y ?? 0;
    const radius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
    const transition = doc.startViewTransition(commit);
    transition.ready
      .then(() => {
        root.animate(
          { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
          { duration: REVEAL_MS, easing: "cubic-bezier(0.65, 0, 0.35, 1)", pseudoElement: "::view-transition-new(root)" },
        );
      })
      .catch(() => undefined);
  }, []);

  return [theme, toggle];
}

export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
}

/** Read a CSS custom property from :root (e.g. the orb colour for WebGL). */
export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
