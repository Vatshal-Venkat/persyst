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

/** Workspace shell: a sticky sidebar of sections beside the page, on one wide grid. */
export function ConnectLayout() {
  const mainRef = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  // Catalog, wizard and source pages all live under "Connectors".
  const inConnectors = pathname === "/connect" || /^\/connect\/(new|sources|welcome)/.test(pathname);
  return (
    <div className="shell">
      <TopBar mode="connect" />
      <main className="shell-main" ref={mainRef}>
        <SmoothScroll wrapper={mainRef}>
          <div className="column-wide connect-frame">
            <nav className="connect-side" aria-label="Connect">
              <span className="micro connect-side-label">Workspace</span>
              {NAV.map((n) => (
                <NavLink
                  key={n.to}
                  to={n.to}
                  end={n.end}
                  className={({ isActive }) => `connect-side-link${(n.end ? inConnectors : isActive) ? " is-active" : ""}`}
                >
                  {n.label}
                </NavLink>
              ))}
            </nav>
            <div className="connect-page">
              <Outlet />
            </div>
          </div>
        </SmoothScroll>
      </main>
    </div>
  );
}
