/**
 * The signature element: a core + 6 droplets that drift, touch and melt like mercury.
 * Primary renderer: three.js metaball shader. Fallback: SVG goo filter (no WebGL / tests).
 * Moods glide (GSAP) so changes never jump. Reduced motion: static droplets.
 */
import gsap from "gsap";
import { useEffect, useMemo, useRef, useState } from "react";

import { cssVar, prefersReducedMotion } from "../../lib/theme";
import type { MetaballRenderer } from "./MetaballRenderer";
import { BLOB_COUNT, MOODS, OrbPhysics, type Blob, type Mood } from "./moods";
import "./ThinkingOrbs.css";
import { webglAvailable } from "./webgl";

type RendererModule = typeof import("./MetaballRenderer");
let rendererModule: Promise<RendererModule> | null = null;
/** three.js is loaded on first use, so it never blocks the first paint. */
function loadRenderer(): Promise<RendererModule> {
  rendererModule ??= import("./MetaballRenderer");
  return rendererModule;
}

const SIZES = {
  large: { w: 250, h: 225 },
  medium: { w: 120, h: 108 },
} as const;

export function ThinkingOrbs({
  mood = "idle",
  size = "large",
  caption,
  active = false,
}: {
  mood?: Mood;
  size?: keyof typeof SIZES;
  caption?: string;
  /** Halo glows while work is in progress. */
  active?: boolean;
}) {
  const { w, h } = SIZES[size];
  const physics = useMemo(() => new OrbPhysics(mood), []); // eslint-disable-line react-hooks/exhaustive-deps
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const circlesRef = useRef<(SVGEllipseElement | null)[]>([]);
  const reduced = useMemo(() => prefersReducedMotion(), []);
  // SVG draws immediately; the WebGL renderer takes over once three.js has loaded.
  const [gl, setGl] = useState<RendererModule | null>(null);
  const useGl = gl !== null;
  useEffect(() => {
    if (!webglAvailable()) return;
    let alive = true;
    loadRenderer()
      .then((mod) => alive && setGl(mod))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  // Glide current parameters toward the mood's target.
  useEffect(() => {
    const tween = gsap.to(physics.params, { ...MOODS[mood], duration: 1.1, ease: "power2.out", overwrite: true });
    return () => {
      tween.kill();
    };
  }, [mood, physics]);

  useEffect(() => {
    let renderer: MetaballRenderer | null = null;
    let observer: MutationObserver | null = null;
    if (gl && canvasRef.current) {
      try {
        renderer = new gl.MetaballRenderer(canvasRef.current, w, h);
        const applyColor = () => renderer?.setColor(cssVar("--orb"));
        applyColor();
        observer = new MutationObserver(applyColor);
        observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
      } catch {
        renderer = null;
      }
    }

    const scale = 1 / h; // blob units are fractions of cluster height
    const drawSvg = (blobs: Blob[]) => {
      blobs.forEach((b, i) => {
        const c = circlesRef.current[i];
        if (!c) return;
        const cx = w / 2 + b.x / scale;
        const cy = h / 2 + b.y / scale;
        const st = Math.max(1, b.s ?? 1);
        c.setAttribute("cx", String(cx));
        c.setAttribute("cy", String(cy));
        c.setAttribute("rx", String((b.r * st) / scale));
        c.setAttribute("ry", String(b.r / Math.sqrt(st) / scale));
        c.setAttribute("transform", `rotate(${((b.a ?? 0) * 180) / Math.PI} ${cx} ${cy})`);
      });
    };
    const draw = (blobs: Blob[]) => (renderer ? renderer.render(blobs) : drawSvg(blobs));

    if (reduced) {
      // Static droplets, a moment into the motion so they're spread out.
      let blobs: Blob[] = [];
      for (let i = 0; i < 40; i++) blobs = physics.step(0.03);
      draw(blobs);
      return () => {
        observer?.disconnect();
        renderer?.dispose();
      };
    }

    let frame = 0;
    let last = performance.now();
    let visible = true;
    const io =
      typeof IntersectionObserver !== "undefined"
        ? new IntersectionObserver((entries) => {
            visible = entries.some((e) => e.isIntersecting);
          })
        : null;
    if (stageRef.current) io?.observe(stageRef.current); // pause drawing when off-screen

    const loop = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      if (visible) draw(physics.step(dt));
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => {
      cancelAnimationFrame(frame);
      io?.disconnect();
      observer?.disconnect();
      renderer?.dispose();
    };
  }, [gl, w, h, physics, reduced]);

  return (
    <div className={`orbs orbs-${size}${active ? " orbs-active" : ""}`} style={{ width: w }}>
      <div ref={stageRef} className="orbs-stage" style={{ width: w, height: h }} aria-hidden="true">
        <div className="orbs-halo" />
        {useGl ? (
          <canvas ref={canvasRef} className="orbs-canvas" style={{ width: w, height: h }} />
        ) : (
          <svg className="orbs-svg" width={w} height={h} viewBox={`0 0 ${w} ${h}`}>
            <defs>
              <filter id={`goo-${size}`} x="-30%" y="-30%" width="160%" height="160%">
                <feGaussianBlur in="SourceGraphic" stdDeviation={size === "large" ? 9 : 4.5} result="blur" />
                <feColorMatrix in="blur" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 21 -9" />
              </filter>
            </defs>
            <g filter={`url(#goo-${size})`} fill="currentColor">
              {Array.from({ length: BLOB_COUNT }, (_, i) => (
                <ellipse
                  key={i}
                  ref={(el) => {
                    circlesRef.current[i] = el;
                  }}
                  cx={w / 2}
                  cy={h / 2}
                  rx={i === 0 ? h * 0.135 : 0}
                  ry={i === 0 ? h * 0.135 : 0}
                />
              ))}
            </g>
          </svg>
        )}
      </div>
      {caption !== undefined && (
        <div className="orbs-caption" role="status" aria-live="polite">
          <span key={caption} className="orbs-caption-text">
            {caption}
            <span className="orbs-dots" aria-hidden="true">
              <i>.</i>
              <i>.</i>
              <i>.</i>
            </span>
          </span>
        </div>
      )}
    </div>
  );
}
