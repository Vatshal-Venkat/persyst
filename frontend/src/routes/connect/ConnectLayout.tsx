import { useRef } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { TopBar } from "../../components/TopBar";
import { SmoothScroll } from "../../lib/smoothScroll";
import "./connect.css";

const NAV = [
  { to: "/connect", label: "Connectors", end: true },
  { to: "/connect/requests", label: "Requests" },
  { to: "/connect/users", label: "People" },
  { to: "/connect/usage", label: "Usage" },
  { to: "/connect/audit", label: "Audit log" },
];

export function ConnectLayout() {
  const mainRef = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  // Catalog, wizard and source pages all live under "Connectors".
  const inConnectors = pathname === "/connect" || /^\/connect\/(new|sources|welcome)/.test(pathname);
  return (
    <div className="shell" style={{ gridTemplateRows: "auto auto 1fr" }}>
      <TopBar mode="connect" />
      <nav className="connect-nav" aria-label="Connect">
        <div className="column-wide connect-nav-inner">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              className={({ isActive }) => `connect-nav-link${(n.end ? inConnectors : isActive) ? " is-active" : ""}`}
            >
              {n.label}
            </NavLink>
          ))}
        </div>
      </nav>
      <main className="shell-main" ref={mainRef}>
        <SmoothScroll wrapper={mainRef}>
          <div className="column-wide connect-page">
            <Outlet />
          </div>
        </SmoothScroll>
      </main>
    </div>
  );
}
