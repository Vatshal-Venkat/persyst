import type { ReactNode } from "react";

import { Hairline } from "../../components/Hairline";
import { ThinkingOrbs } from "../../components/orbs/ThinkingOrbs";
import { ThemeToggle } from "../../components/ThemeToggle";
import "./auth.css";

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
  return (
    <div className="auth">
      <header className="auth-top">
        <span className="wordmark">PERSYST</span>
        <ThemeToggle />
      </header>
      <main className="auth-main">
        <div className="auth-card fade-in">
          {orbs && (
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
      </main>
    </div>
  );
}
