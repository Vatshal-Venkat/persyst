/** A 1px hairline that draws itself across (GSAP) the first time it scrolls into view. */
import gsap from "gsap";
import { useEffect, useRef } from "react";

import { prefersReducedMotion } from "../lib/theme";

export function Hairline({ strong = false, delay = 0 }: { strong?: boolean; delay?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || prefersReducedMotion() || typeof IntersectionObserver === "undefined") return;
    gsap.set(el, { scaleX: 0, transformOrigin: "0% 50%" });
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          gsap.to(el, { scaleX: 1, duration: 0.9, delay, ease: "expo.out" });
          io.disconnect();
        }
      },
      { threshold: 0 },
    );
    io.observe(el);
    return () => {
      io.disconnect();
      gsap.killTweensOf(el);
    };
  }, [delay]);
  return (
    <div
      ref={ref}
      aria-hidden="true"
      style={{ height: 1, background: strong ? "var(--line-strong)" : "var(--line)", width: "100%" }}
    />
  );
}
