import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";

import { useIsAdmin } from "../lib/auth";
import { AccountMenu } from "./AccountMenu";
import { RolePill, type Mode } from "./RolePill";
import { StatusOrb } from "./StatusOrb";
import { ThemeToggle } from "./ThemeToggle";
import "./TopBar.css";
import { UsageMenu } from "./UsageMenu";
import { useHealth } from "./useHealth";

export function TopBar({ mode, center, actions }: { mode: Mode; center?: ReactNode; actions?: ReactNode }) {
  const admin = useIsAdmin();
  const navigate = useNavigate();
  const healthState = useHealth();
  return (
    <header className="topbar">
      <div className="topbar-left">
        <Link to="/" className="wordmark" aria-label="Persyst home">
          PERSYST
        </Link>
      </div>
      <div className="topbar-center">
        {admin && <RolePill mode={mode} onChange={(m) => navigate(m === "ask" ? "/" : "/connect")} />}
        {center}
      </div>
      <div className="topbar-right">
        <div className="toolbar" role="toolbar" aria-label="Tools">
          <span className="toolbar-status">
            <StatusOrb
              state={healthState}
              label={healthState === "up" ? "All systems working" : healthState === "degraded" ? "Responding slowly" : "Service unavailable"}
            />
          </span>
          <span className="toolbar-sep" aria-hidden="true" />
          {actions}
          {admin && <UsageMenu />}
          <ThemeToggle />
        </div>
        <AccountMenu />
      </div>
    </header>
  );
}
