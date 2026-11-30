/** Lenis smooth scrolling for a scroll container (off for reduced motion). */
import Lenis from "lenis";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { prefersReducedMotion } from "./theme";

interface Scroller {
  /** Scroll to the bottom (chat) or to an element. */
  scrollTo: (target: "bottom" | "top" | HTMLElement, opts?: { immediate?: boolean }) => void;
}

const ScrollContext = createContext<Scroller>({ scrollTo: () => undefined });

export function useScroller(): Scroller {
  return useContext(ScrollContext);
}

export function SmoothScroll({
  wrapper,
  children,
}: {
  wrapper: RefObject<HTMLElement | null>;
  children: ReactNode;
}) {
  const lenisRef = useRef<Lenis | null>(null);
  const [api] = useState<Scroller>(() => ({
    scrollTo: (target, opts) => {
      const el = wrapper.current;
      if (!el) return;
      const lenis = lenisRef.current;
      const dest = target === "bottom" ? el.scrollHeight : target === "top" ? 0 : target;
      if (lenis) {
        lenis.scrollTo(dest, { immediate: opts?.immediate ?? false, duration: 0.9 });
      } else if (typeof dest === "number") {
        el.scrollTo({ top: dest });
      } else {
        dest.scrollIntoView({ block: "start" });
      }
    },
  }));

  useEffect(() => {
    const el = wrapper.current;
    if (!el || prefersReducedMotion()) return;
    const lenis = new Lenis({
      wrapper: el,
      content: (el.firstElementChild as HTMLElement | null) ?? el,
      lerp: 0.12,
      smoothWheel: true,
    });
    lenisRef.current = lenis;
    let frame = 0;
    const raf = (time: number) => {
      lenis.raf(time);
      frame = requestAnimationFrame(raf);
    };
    frame = requestAnimationFrame(raf);
    return () => {
      cancelAnimationFrame(frame);
      lenis.destroy();
      lenisRef.current = null;
    };
  }, [wrapper]);

  return <ScrollContext.Provider value={api}>{children}</ScrollContext.Provider>;
}
