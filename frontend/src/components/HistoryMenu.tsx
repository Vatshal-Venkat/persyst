import { useState } from "react";
import { useNavigate } from "react-router";

import { clearActiveConversation } from "../lib/activeConversation";
import { chat } from "../lib/api/endpoints";
import type { Conversation } from "../lib/api/types";
import { relativeTime } from "../lib/format";
import { IconClose, IconHistory, IconPlus } from "./icons";
import { Dropdown, IconButton } from "./ui/ui";

export function HistoryMenu({ currentId }: { currentId?: string }) {
  const navigate = useNavigate();
  const [items, setItems] = useState<Conversation[]>();
  const load = () => chat.conversations().then(setItems).catch(() => setItems([]));

  return (
    <Dropdown
      width={320}
      trigger={({ open, toggle }) => (
        <IconButton
          label="History"
          aria-expanded={open}
          onClick={() => {
            toggle();
            if (!open) void load();
          }}
        >
          <IconHistory />
        </IconButton>
      )}
    >
      {(close) => (
        <div>
          <div className="row" style={{ padding: "0 14px 8px" }}>
            <span className="section-title">History</span>
            <span className="spacer" />
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                close();
                clearActiveConversation();
                navigate("/");
              }}
            >
              <IconPlus width={12} height={12} /> New
            </button>
          </div>
          {items === undefined && <div className="muted" style={{ padding: "4px 14px", fontSize: 12.5 }}>Loading…</div>}
          {items?.length === 0 && <div className="muted" style={{ padding: "4px 14px", fontSize: 12.5 }}>No conversations yet.</div>}
          {items?.map((c) => (
            <div key={c.id} className={`panel-item${c.id === currentId ? " is-active" : ""}`} style={{ paddingRight: 8 }}>
              <button
                type="button"
                style={{ flex: 1, minWidth: 0, textAlign: "left", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                onClick={() => {
                  close();
                  navigate(`/c/${c.id}`);
                }}
              >
                {c.title}
              </button>
              <span className="panel-item-sub">{relativeTime(c.updated_at)}</span>
              <button
                type="button"
                className="text-btn"
                aria-label={`Delete conversation ${c.title}`}
                onClick={() => {
                  void chat.remove(c.id).then(() => {
                    void load();
                    if (c.id === currentId) {
                      clearActiveConversation();
                      navigate("/");
                    }
                  });
                }}
              >
                <IconClose width={11} height={11} />
              </button>
            </div>
          ))}
        </div>
      )}
    </Dropdown>
  );
}
