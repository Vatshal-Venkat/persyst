import { useEffect, useState } from "react";
import { useNavigate } from "react-router";

import { notifications } from "../lib/api/endpoints";
import type { Notifications } from "../lib/api/types";
import { useAuth } from "../lib/auth";
import { relativeTime } from "../lib/format";
import { CopyPill, Dropdown, IconButton } from "./ui/ui";

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const letters = parts.length > 1 ? parts[0]![0]! + parts[parts.length - 1]![0]! : (parts[0] ?? "?").slice(0, 2);
  return letters.toUpperCase();
}

export function AccountMenu() {
  const { me, logout } = useAuth();
  const navigate = useNavigate();
  const [notes, setNotes] = useState<Notifications>();

  const load = () =>
    notifications
      .list()
      .then(setNotes)
      .catch(() => undefined);
  useEffect(() => {
    void load();
    const id = window.setInterval(load, 60_000);
    return () => window.clearInterval(id);
  }, []);

  if (!me) return null;
  const unread = notes?.unread ?? 0;

  return (
    <Dropdown
      width={300}
      trigger={({ open, toggle }) => (
        <IconButton
          className="avatar-btn"
          label={unread ? `Account, ${unread} unread notifications` : "Account"}
          aria-expanded={open}
          onClick={() => {
            toggle();
            if (!open) void load();
          }}
        >
          <span className="avatar-initials" aria-hidden="true">
            {initials(me.user.full_name)}
          </span>
          {unread > 0 && <span className="icon-badge" aria-hidden="true" />}
        </IconButton>
      )}
    >
      {(close) => (
        <>
          <div className="panel-section account-head">
            <span className="account-name">{me.user.full_name}</span>
            <span className="muted" style={{ fontSize: 12 }}>
              @{me.user.username} · {me.user.role}
            </span>
          </div>
          <div className="panel-section">
            <div className="section-title">Company</div>
            <div style={{ fontSize: 13.5, marginTop: 4 }}>{me.tenant.name}</div>
            <div className="account-tenant">
              <span className="tenant-code" aria-label="Tenant ID">
                {me.tenant.tenant_id}
              </span>
              <CopyPill value={me.tenant.tenant_id} label="Copy ID" />
            </div>
          </div>
          <div className="panel-section" style={{ paddingLeft: 0, paddingRight: 0 }}>
            <div className="row" style={{ padding: "0 14px 4px" }}>
              <span className="section-title">Notifications</span>
              <span className="spacer" />
              {unread > 0 && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => void notifications.readAll().then(load)}
                >
                  Mark all read
                </button>
              )}
            </div>
            {!notes?.items.length && <div className="muted" style={{ padding: "4px 14px", fontSize: 12.5 }}>Nothing yet.</div>}
            {notes?.items.slice(0, 6).map((n) => (
              <button
                key={n.id}
                type="button"
                className="note-item"
                onClick={() => {
                  if (!n.read_at) void notifications.read(n.id).then(load);
                  if (n.link) {
                    close();
                    navigate(n.link.startsWith("/connectors") ? n.link.replace("/connectors", "/connect") : n.link);
                  }
                }}
              >
                <span className="note-item-title">
                  {!n.read_at && <span className="note-unread" aria-label="Unread" />}
                  {n.title}
                </span>
                <span className="note-item-body">
                  {n.body ? `${n.body} · ` : ""}
                  {relativeTime(n.created_at)}
                </span>
              </button>
            ))}
          </div>
          <div className="panel-section" style={{ paddingLeft: 0, paddingRight: 0 }}>
            <button
              type="button"
              className="panel-item"
              onClick={() => {
                close();
                navigate("/change-password");
              }}
            >
              Change password
            </button>
            <button
              type="button"
              className="panel-item"
              onClick={() => {
                close();
                void logout().then(() => navigate("/login"));
              }}
            >
              Sign out
            </button>
          </div>
        </>
      )}
    </Dropdown>
  );
}
