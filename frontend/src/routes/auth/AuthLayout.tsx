import { useEffect, useState, type ReactNode } from "react";

import { Hairline } from "../../components/Hairline";
import { ThinkingOrbs } from "../../components/orbs/ThinkingOrbs";
import { ThemeToggle } from "../../components/ThemeToggle";
import "./auth.css";

const WIDE = "(min-width: 960px)";

/** True on screens wide enough for the split brand | form layout. */
function useWide(): boolean {
  const [wide, setWide] = useState(() => window.matchMedia?.(WIDE).matches ?? false);
  useEffect(() => {
    const mq = window.matchMedia?.(WIDE);
    if (!mq) return;
    const onChange = () => setWide(mq.matches);
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);
  return wide;
}

const POINTS = [
  "Connect databases, warehouses, tools and APIs.",
  "Ask in plain English. Every answer shows the query it ran.",
  "Read-only, always. Your data never changes.",
];

export function AuthLayout({
  title,
  subtitle,
  children,
  footer,
  orbs = true,
}: {
  title: string;
  subtitle?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  orbs?: boolean;
}) {
  const wide = useWide();
  return (
    <div className="auth">
      <header className="auth-top">
        <span className="wordmark">PERSYST</span>
        <ThemeToggle />
      </header>
      <main className={`auth-main${wide ? " auth-split" : ""}`}>
        {wide && (
          <section className="auth-brand" aria-label="About Persyst">
            <div className="auth-brand-orb">{orbs && <ThinkingOrbs size="large" mood="idle" />}</div>
            <div className="auth-brand-copy">
              <span className="micro">Persyst</span>
              <p className="auth-brand-title">Ask your company's data anything.</p>
              <ol className="auth-points">
                {POINTS.map((p, i) => (
                  <li key={p}>
                    <span className="auth-point-num tabular">{String(i + 1).padStart(2, "0")}</span>
                    {p}
                  </li>
                ))}
              </ol>
            </div>
          </section>
        )}
        <div className="auth-panel">
          <div className="auth-card fade-in">
            {orbs && !wide && (
              <div className="auth-orbs">
                <ThinkingOrbs size="medium" mood="idle" />
              </div>
            )}
            <h1 className="auth-title">{title}</h1>
            {subtitle && <p className="auth-subtitle">{subtitle}</p>}
            <Hairline />
            <div className="auth-body">{children}</div>
            {footer && <div className="auth-footer">{footer}</div>}
          </div>
        </div>
      </main>
    </div>
  );
}
